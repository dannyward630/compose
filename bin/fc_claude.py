import json, os, shlex, tempfile, time
from pathlib import Path
import fc_mcp, fc_accessfile, fc_accounts, fc_core, fc_config, fc_where, fc_proc, fc_readguard, fc_figmaauth


def is_claude(model):
    return model == "claude" or str(model).startswith("claude:")

def claude_id(model):
    """The --model value for a Claude model id, or None for bare `claude` (Claude Code's own default)."""
    return (model.split(":", 1)[1] or None) if str(model).startswith("claude:") else None


def headless_env():
    """The environment for a Claude Code process the CLI runs headless: no COMPOSE_* but a scratch COMPOSE_CONFIG, above all
    not the herdr tab's role, project, and worktree, so the plugin's hooks treat it as no one's session (a team lead's Stop hook
    would park a watch in it, and its guard would block an implementer's edits). No secret vars either: its tools run project code.
    No ANTHROPIC_* either (an API key, an auth token, a base URL pointed at OpenRouter, a model override): it bills to the subscription."""
    return {k: v for k, v in fc_core.clean_env().items()
            if (not k.startswith("COMPOSE_") or k == "COMPOSE_CONFIG") and not k.startswith("ANTHROPIC_")}

# Every teammate but the team lead compacts at 150k: each turn re-sends the whole session, and `reenter` points a compacted one back at its brief.
# The lead's window is only a backstop above the ceiling: the Stop hook in fc_rewake restarts or compacts it first, but a long turn has no Stop (#634).
# It goes in the `--settings` env because CLAUDE_CODE_AUTO_COMPACT_WINDOW outranks the --autocompact flag, so a user's own value would win.
AUTOCOMPACT_WINDOW = "150000"
def lead_window():
    return str(max(200000, fc_config.COMPACT["ceiling"] + 50000))
NO_ATTRIBUTION = json.dumps({"attribution": {"commit": "", "pr": ""}})  # `--settings` outranks the user settings: no Co-Authored-By trailer or "Generated with" line on any commit a Claude session makes
def crew_mode() -> str:
    """The `--permission-mode` of a teammate session: every check skipped only when the person picked full access (fc_access)."""
    return "bypassPermissions" if fc_config.ACCESS == "full" else "auto"

def record_rules():
    """The `permissions.deny` rules for the access record's folder: an Edit rule covers every tool of Claude Code's own that edits a file.
    A session on an added account keeps its memory and plans in that folder, so there the rules name the files instead: every record and lock, and in each
    account's folder every file with a dot in its name, its sign-in and settings among them. Claude Code 2.1.358 was seen to refuse those and to write the memory."""
    folder = f"~/{fc_accessfile.access_file().parent.relative_to(Path.home())}"
    if not fc_accounts.holds(os.environ.get("CLAUDE_CONFIG_DIR")):
        return [f"Edit({folder}/**)"]
    return [f"Edit({folder}/*.*)", f"Edit({folder}/{fc_accounts.root().name}/*/*.*)"]

def crew_settings(role, cwd):
    """The `--settings` JSON of a teammate session in `cwd`."""
    enabled = {}
    try:
        enabled = (json.loads((Path.home() / ".claude" / "settings.json").read_text()).get("enabledPlugins") or {})
    except (OSError, ValueError):
        pass
    keep = fc_mcp.keeps_skills(role)
    env = {"ENABLE_TOOL_SEARCH": "true", "CLAUDE_CODE_AUTO_COMPACT_WINDOW": lead_window() if role == "orchestrator" else AUTOCOMPACT_WINDOW}
    deny = fc_figmaauth.check(role, cwd)[0]  # a Figma writer whose plugin server lost its sign-in goes on the claude.ai connector (#493)
    return json.dumps({"attribution": {"commit": "", "pr": ""}, "env": env,
                       "permissions": {"denyInsteadOfPrompting": True, "deny": record_rules()}, "enableAllProjectMcpServers": True,  # nobody watches the pane: refuse, never ask
                       **({"skipDangerousModePermissionPrompt": True} if fc_config.ACCESS == "full" else {}),  # its warning would park the session
                       "enabledPlugins": {k: False for k in enabled if not k.startswith("compose@") and not (keep and k.startswith("figma@"))},
                       **({"deniedMcpServers": [{"serverName": s} for s in deny]} if deny else {})})

def start_refusal(role, cwd, added=None):
    """(why, folder): why a Claude teammate in `cwd` must not start, or None, and the folder when it is for trust. Its folder or `added` (the repo it gets by --add-dir, which Claude Code
    asks about too) is not trusted, or it is a Figma writer with no Figma write tool to get (#493)."""
    folder = next((p for p in (cwd, added) if p and claude_trusted(p) is False), None)
    return (untrusted(folder), folder) if folder else (fc_figmaauth.check(role, cwd)[1], None)

def spill_settings(argv, path):
    """`argv` of a Claude teammate with its `--settings` JSON and its `--disallowedTools` patterns moved into the file `path`, so the
    command typed into the pane stays short. Both grow with the machine (one pattern per installed MCP server, one entry per plugin),
    and a typed line past fc_herdr.TYPED_LINE_MAX (1024 bytes in the tty) is cut by a shell that is still starting. The patterns join `permissions.deny`,
    which Claude Code applies as it does the flag (the same tools stay out of the session)."""
    argv = list(argv)
    i = argv.index("--settings")
    settings = json.loads(argv[i + 1])
    if "--disallowedTools" in argv:
        j = argv.index("--disallowedTools")
        end = next((k for k in range(j + 1, len(argv)) if argv[k].startswith("--")), len(argv))
        settings.setdefault("permissions", {}).setdefault("deny", []).extend(argv[j + 1:end])
        del argv[j:end]
        i = argv.index("--settings")
    fc_core.atomic_write(path, json.dumps(settings, indent=2))
    argv[i + 1] = str(path)
    return argv

REPO_INSTRUCTIONS = ("CLAUDE.md", ".claude/CLAUDE.md", "AGENTS.md")
def repo_instructions(cwd):
    """The repo's own instruction files at `cwd`, for a session started in --restricted, which drops every CLAUDE.md with the
    user's: each one that exists, under its path, as one system-prompt addition, or None. `@` imports are not followed."""
    found = [(name, (Path(cwd) / name).read_text(errors="replace").strip()) for name in REPO_INSTRUCTIONS if (Path(cwd) / name).is_file()]
    return "\n\n".join(f"Contents of {name} (this repo's instructions):\n\n{text}" for name, text in found if text) or None

def claude_once(cwd, prompt, timeout=900, model=None, tools="Read,Edit,Write,Bash,Grep,Glob", effort=None, keep=1500):
    """One-shot baseline through Claude Code on the subscription, with only `tools`. Marginal cost $0; the CLI's own cost figure is recorded for reference.
    The reply text it returns is its last `keep` characters (a verdict comes last), or the whole reply when `keep` is None (a caller that parses a JSON object out of it).
    It starts lean, without the user's CLAUDE.md, skills, plugins, hooks, and MCP servers, which cost ~200K input tokens a call;
    the repo's own CLAUDE.md and AGENTS.md go into its system prompt instead."""
    # --model is explicit because ~/.claude/settings.json may carry a launcher-injected default that headless runs cannot use.
    guard = fc_readguard.guard_file(cwd)
    settings = {**json.loads(NO_ATTRIBUTION), "permissions": {"deny": record_rules()}}
    if guard.exists():  # --restricted fires --settings hooks, --safe-mode does not; a PreToolUse hook blocks only on exit 2 or a deny
        settings["hooks"] = {"PreToolUse": [
            {"matcher": "Read|Grep|Glob|Bash", "hooks": [{"type": "command", "command": fc_readguard.command(guard) + " || exit 2"}]}]}
    cmd = ["claude", "-p", prompt, "--output-format", "json", "--model", model or os.environ.get("COMPOSE_CLAUDE_MODEL", "claude-sonnet-5-5"),
           "--settings", json.dumps(settings), "--permission-mode", "acceptEdits", "--tools", tools, "--allowedTools", tools, "--restricted", "--strict-mcp-config"]
    if effort:
        cmd += ["--effort", effort]
    if own := repo_instructions(cwd):
        cmd += ["--append-system-prompt", own]
    # One that can run a command (an implementer) gets the browser host as BP_HOST: its config is a scratch one, where bp finds none.
    p = fc_proc.run(cmd, cwd=cwd, env={**headless_env(), **(fc_where.bp_env() if "Bash" in tools.split(",") else {})}, timeout=timeout)
    try:
        out = json.loads(p.stdout)
    except json.JSONDecodeError:
        out = {}
    if out.get("is_error"):
        raise RuntimeError(f"claude -p error: {str(out.get('result', ''))[:300]}")
    usage = out.get("usage", {})
    tokens_in = usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
    fc_core.LEDGER.add("claude-subscription", tokens_in, usage.get("output_tokens", 0), 0.0, reference=out.get("total_cost_usd"))
    reply = str(out.get("result", ""))
    return None, (reply if keep is None else reply[-keep:]), out.get("num_turns", 0), {"tokens_in": tokens_in, "tokens_out": usage.get("output_tokens", 0),
                                                                                "cost": 0.0, "reference_cost": out.get("total_cost_usd")}

def claude_json(system, user, model, timeout=300, effort=None):
    """The reply text of one tool-less Claude Code call on the subscription, for a caller that wants JSON back: `system` replaces
    Claude Code's own system prompt and `user` goes in on stdin. --safe-mode leaves out the user's CLAUDE.md, skills, plugins, hooks
    and MCP servers, and an empty folder means no repo's instructions are read either."""
    with tempfile.TemporaryDirectory() as cwd:
        cmd = ["claude", "-p", "--safe-mode", "--tools", "", "--system-prompt", system, "--output-format", "json", "--no-session-persistence",
               "--model", claude_id(model) or os.environ.get("COMPOSE_CLAUDE_MODEL", "claude-sonnet-5-5"), "--settings", NO_ATTRIBUTION]
        if effort:
            cmd += ["--effort", effort]
        p = fc_proc.run(cmd, cwd=cwd, env=headless_env(), timeout=timeout, input=user)
    try:
        out = json.loads(p.stdout)
    except json.JSONDecodeError:
        out = {}
    if not out or out.get("is_error"):
        raise RuntimeError(f"claude -p error: {str(out.get('result') or p.stderr or p.stdout)[:300]}")
    usage = out.get("usage", {})
    tokens_in = usage.get("input_tokens", 0) + usage.get("cache_read_input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
    fc_core.LEDGER.add("claude-subscription", tokens_in, usage.get("output_tokens", 0), 0.0, reference=out.get("total_cost_usd"))
    return str(out.get("result") or "")

def state_file():
    """The .claude.json Claude Code keeps folder trust in: in its config folder when $CLAUDE_CONFIG_DIR names one, else in the home folder.
    Absolute, as the one a pane is given (fc_host.pane_env)."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home()).absolute() / ".claude.json"

def claude_trusted(path, file=None):
    """Whether Claude Code has accepted its folder-trust dialog for `path` in state_file(), or in `file` (None when it cannot tell), by Claude Code's own rule:
    in a repo, the repo's main checkout or a folder from `path` up to the repo's top accepted it, and a folder above the repo never
    counts, so a repo nested in a trusted folder still asks; outside git, `path` or any parent accepted it.
    An untrusted folder parks a new session at the trust prompt, so `crew start` says so instead of starting one."""
    try:
        state = json.loads((file or state_file()).read_text())
    except (OSError, ValueError):
        return None
    projects = (state.get("projects") or {}) if isinstance(state, dict) else None
    if not isinstance(projects, dict):
        return None
    c = fc_core.checkout(path)
    top, main = (c.top, c.main) if c else (None, None)
    folders = [p for p in (path, *path.parents) if not top or p.is_relative_to(top)] + ([main] if main else [])
    return any(isinstance(e := projects.get(str(p)), dict) and e.get("hasTrustDialogAccepted") for p in folders)

def keep_trust(folder, yes=True, file=None):
    """Record Claude Code's trust for `folder` in state_file(), or in the `file` it was written to, or with `yes` false take it back. True when the file says so. Trust is recorded for a repo
    compose has just made of an empty folder Claude Code trusted through a parent a moment before (git init ends that trust), and for a
    folder the person trusts (`compose access`). This entry is what Claude Code's docs name for trusting a folder by hand.
    Running sessions rewrite the file, so this takes the lock they take, and writes nothing when it cannot get it or the file moved meanwhile."""
    path = Path(file or state_file()).resolve()
    lock, tmp = path.with_name(path.name + ".lock"), None
    for _ in range(50):
        try:
            lock.mkdir()
            break
        except FileExistsError:
            time.sleep(0.1)
        except OSError:
            return False
    else:
        return False
    try:
        before = path.read_bytes()
        state = json.loads(before)
        projects = state.get("projects") or {}
        if not yes and str(folder) not in projects:
            return True
        state["projects"] = projects
        projects[str(folder)] = {**(projects.get(str(folder)) or {}), "hasTrustDialogAccepted": yes}
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)  # mode 600: the file holds account details
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2)
        if path.read_bytes() != before:
            return False
        os.replace(tmp, path)
        tmp = None
        return True
    except (OSError, ValueError, AttributeError, TypeError):  # the last two: a file of another shape
        return False
    finally:
        if tmp:
            os.unlink(tmp)
        lock.rmdir()

def untrusted(path):
    """The refusal in words a person can act on. It names the one folder whose yes covers every worktree: the repo's main checkout."""
    folder = fc_core.main_checkout(path)
    return (f"Claude Code has never trusted {folder}, so a teammate there would wait at its trust question. The product owner answers it, once: "
            f"in the Compose app, or with `compose access trust {shlex.quote(str(folder))}` in their own terminal. That covers every worktree of the folder. "
            "Then start this teammate again: compose checks anew each time.")
