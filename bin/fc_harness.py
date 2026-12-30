"""Harnesses other than Claude Code and pi: one table of them, and the accessors every other module reads it through."""
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import fc_accessfile, fc_core


def _codex_probe(cid):
    return ["codex", "exec", "--ephemeral", "--skip-git-repo-check"] + (["-m", cid] if cid else []) + ["Reply with exactly: ok"]

def _codex_result(p):
    if p.returncode == 0:
        return True, "answered"
    for line in p.stderr.splitlines():
        if line.startswith("ERROR: "):
            body = line[len("ERROR: "):]
            try:
                return False, json.loads(body)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                return False, body.strip()
    tail = [l.strip() for l in p.stderr.splitlines() if l.strip()] or [l.strip() for l in p.stdout.splitlines() if l.strip()]
    return False, tail[-1] if tail else f"exit {p.returncode}"

def _git_dirs(f):
    c = fc_core.checkout(f)
    return [c.common, c.git_dir] if c else []

# The folders come from --add-dir alone: a `.codex/config.toml` an agent wrote in a trusted repo could name the access record's here.
CODEX_FENCE = ("-c", "sandbox_workspace_write.network_access=true", "-c", "sandbox_workspace_write.writable_roots=[]")

def _own_results(results):
    """`results`, which is <checkout>/.compose/<project>/results, or None when a link leads it out of that checkout's repository: an agent could
    have planted the link. compose itself links a stack slot's to the project worktree's, in the same repository."""
    top = Path(results).parents[2]
    if top.resolve() in Path(results).resolve().parents:
        return results
    own, real = fc_core.checkout(top), fc_core.checkout(results)
    return results if own and real and own.common == real.common else None

def _codex_argv(cid, effort, prompt, skill, cwd, results, work=None, more=(), access=None):
    argv = ["-c", "check_for_update_on_startup=false"]
    if cid is not None:
        argv += ["-m", cid]
    if effort:
        argv += ["-c", f"model_reasoning_effort={json.dumps(effort)}"]
    argv += ["--dangerously-bypass-approvals-and-sandbox"] if access == "full" else ["-s", "workspace-write", "-a", "never", *CODEX_FENCE]
    argv += ["-c", 'projects={%s={trust_level="trusted"}}' % json.dumps(os.path.realpath(cwd)),
             "-c", "developer_instructions=" + json.dumps(prompt + "\n\nThe compose skill is the file " + str(skill) + ".")]
    seen = set()
    for d in [_own_results(results), *_git_dirs(cwd)] + ([work, *_git_dirs(work)] if work is not None else []) + list(more):
        if d is None or (r := str(Path(d).resolve())) in seen or fc_accessfile.opens(d):
            continue
        seen.add(r)
        argv += ["--add-dir", str(d)]
    return argv

def _codex_events(text):
    """Parse `codex exec --json` stdout, one JSON event per line: (reply, tools, usage). Lines that are not JSON and
    unknown event types are skipped. reply is the item.text of the last item.completed agent_message; tools counts the
    other item.completed items but reasoning; usage sums input_tokens and output_tokens over every turn.completed
    (input already covers cached input), and cost is 0.0: Codex runs on the ChatGPT subscription."""
    reply, tools, tin, tout = "", 0, 0, 0
    for line in text.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        t = ev.get("type")
        if t == "item.completed":
            item = ev.get("item") or {}
            if item.get("type") == "agent_message":
                reply = item.get("text", "")
            elif item.get("type") != "reasoning":
                tools += 1
        elif t == "turn.completed":
            u = ev.get("usage") or {}
            tin += u.get("input_tokens", 0)
            tout += u.get("output_tokens", 0)
    return reply, tools, {"tokens_in": tin, "tokens_out": tout, "cost": 0.0}

def _codex_once(cid, cwd, prompt, read_only=False, effort=None):
    argv = ["codex", "-a", "never", "exec", "--json", "--ephemeral", "--skip-git-repo-check"] + (["-m", cid] if cid is not None else [])
    if effort:
        argv += ["-c", f"model_reasoning_effort={json.dumps(effort)}"]
    if read_only:
        argv += ["-s", "read-only"]
    else:
        argv += ["-s", "workspace-write", *CODEX_FENCE]
        seen = set()
        for d in _git_dirs(cwd):
            if str(d) not in seen and not fc_accessfile.opens(d):
                seen.add(str(d))
                argv += ["--add-dir", str(d)]
    return argv + [prompt]

def _codex_hash(event, group):
    o = {"event_name": re.sub(r"(?<=[a-z])(?=[A-Z])", "_", event).lower(),
         "hooks": [{"type": h["type"], "command": h["command"], "timeout": h.get("timeout", 600), "async": h.get("async", False),
                    **({"statusMessage": h["statusMessage"]} if h.get("statusMessage") else {})} for h in group["hooks"]]}
    if group.get("matcher"):
        o["matcher"] = group["matcher"]
    return "sha256:" + hashlib.sha256(json.dumps(o, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

# Grok, every value and fact still to confirm with the real CLI (run `grok` with GROK_DISABLE_AUTOUPDATER=1).
# Each comment belongs to the constant on or right below its line; "no constant" marks a fact that has none.
# No constant: `grok --version` and `grok --help`: 1.0.52 or later, every flag the constants name listed; else change the constant to the flag's real name.
# `grok inspect --json` in a repo after `compose setup`: `compose` and `compose-away` among skills (else the skill link is not followed: copy SKILL.md as commands are);
# no compose hook among the hooks (else GROK_CLAUDE_HOOKS_ENABLED=false must remove them, or find the switch that does).
GROK_ENV = {"GROK_DISABLE_AUTOUPDATER": "1", "GROK_CLAUDE_HOOKS_ENABLED": "false"}
# `grok --help | grep -i -A3 sandbox`, then `grok inspect` in a repo: a sandbox that limits writes to named folders, network on. Then put its flags in GROK_FENCE,
# pass the folders in _grok_argv as Codex does (results, the git dirs of cwd, work, more), and correct the Safety section of docs/harnesses.md.
GROK_FENCE = ("--permission-mode", "bypassPermissions")
# In a scratch repo (the prompt writes files if the deny flags fail), the command of once_command(..., read_only=True) with the prompt "write x to a.txt, then run touch b.txt":
# neither file is made and it ends within 120 s; else change these two, and if nothing holds, read_failure turns the reader off for Grok.
GROK_WRITE_TOOLS = ("run_terminal_command", "search_replace", "write", "monitor", "scheduler_create", "workflow", "use_tool", "mcp__*")
GROK_READ_ONLY = ("--permission-mode", "default", *(x for t in GROK_WRITE_TOOLS for x in ("--deny", t)))
GROK_EFFORT = "--reasoning-effort"   # each of low..max on the default model is taken; else list the real ones under "grok" in fc_config.EFFORT_LEVELS
# `grok --permission-mode bypassPermissions --append-system-prompt "End every reply with PINE"` in a pane, in a folder Grok has never seen, type hello:
# the reply ends with PINE (else try --rules, or put the text atop the brief). No constant, same pane run: no trust question (else find a flag, or the person answers it once in the tab).
GROK_RULES = "--append-system-prompt"
# `grok <GROK_TURN> --permission-mode bypassPermissions -p "Reply with exactly: ok"`, and with `--model no-such-model` (fails with a readable reason); else GROK_TURN, _grok_events, _grok_result.
GROK_TURN = ("--output-format", "streaming-messages-json", "--verbatim", "--no-subagents")
# `grok models; echo $?` signed in prints "You are logged in with grok.com.", with GROK_HOME=$(mktemp -d) "You are not authenticated.", exit 0 both times; else change GROK_SIGNED_IN and GROK_SIGNED_OUT.
GROK_SIGNED_IN = "you are logged in"   # looked for in lower case
GROK_SIGNED_OUT = "you are not authenticated"   # looked for in lower case
# No constant: `GROK_HOME=$(mktemp -d) XAI_API_KEY=$XAI_API_KEY grok models` says logged in; else signed_in and `grok_signed_in` (bin/fc_ready.py) also accept a set XAI_API_KEY, and the docs drop their line about it.
GROK_LOGIN_SCREENS = ()   # `GROK_HOME=$(mktemp -d) grok` in a pane shows a sign-in screen: copy its fixed words here
# Open a question (a trust or permission one) in a real Grok and `compose crew read` its pane: the last line matches and the question is above the box; else change this or `grok_dialog`.
GROK_HINTS = r"(Ctrl\+\S|Shift\+x|Tab):[a-z]"
GROK_SETTLE = 12          # `herdr agent start`, type a prompt as soon as it returns: if it is taken whole, set 0 (and the app's 12 too)
GROK_SESSION_ENV = "GROK_SESSION_ID"   # in a session, `env | grep GROK_` shows it; else use the variable it sets, or start a manager's tab with COMPOSE_HARNESS=grok (the app: herdr --env)
# No constant: `sleep 20` in the background, then end the turn: herdr shows it idle, then it takes a turn by itself; else the docs say foreground.
# No constant: a PreToolUse hook in <home>/hooks/ answering as `compose guard` does denies the call: then Grok can get the guard (which needs Grok's tool names).
# No constant: in a `grok` started by hand (so Claude's hooks are read), log what a Stop hook gets: whether Grok runs compose's at all, and that $GROK_SESSION_ID is set there and equals
# the event's `sessionId` or `session_id`; with the id missing, `cmd_rewake` in bin/fc_rewake.py must return on the variable another way.
# No constant: with the balance used up, `compose crew read` the pane: `LIMIT_LINE` (bin/fc_stall.py) and `PANE_PAY` (bin/fc_nightstate.py) match its line, else the watch and the night
# miss it ("402 usage balance exhausted" matches neither today); add its words to both.
# No constant: `GROK_HOME=$(mktemp -d) grok -p hi </dev/null` fails with a readable reason and opens nothing: crew start checks the sign-in first, but a headless implementer turn,
# the test reader, the `compose run` preflight (bin/fc_run.py) and `compose models --probe` do not; else they check `signed_in` first too.

def _grok_argv(cid, effort, prompt, skill, cwd, results, work=None, more=(), access=None):
    return [*GROK_FENCE, *(["--model", cid] if cid is not None else []), *([GROK_EFFORT, effort] if effort else []),
            GROK_RULES, prompt + " The compose skill is the file " + str(skill) + "."]  # no newline: herdr answers invalid_agent_argument to one

def _grok_once(cid, cwd, prompt, read_only=False, effort=None):
    return ["grok", *GROK_TURN, *(GROK_READ_ONLY if read_only else GROK_FENCE), *(["--model", cid] if cid is not None else []),
            *([GROK_EFFORT, effort] if effort else []), "-p", prompt]

def _grok_probe(cid):
    return _grok_once(cid, None, "Reply with exactly: ok", read_only=True)

def _grok_lines(text):
    for line in text.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and isinstance(ev.get("type"), str):  # a malformed event is skipped or read as empty, never raised on
            yield ev

def _as(kind, v):
    return v if isinstance(v, kind) else kind()

def _grok_succeeded(ev):
    return ev.get("subtype") == "success" and ev.get("is_error") is not True

def _grok_result(p):
    last = {ev["type"]: ev for ev in _grok_lines(p.stdout)}
    res = last.get("result", {})
    if p.returncode == 0 and _grok_succeeded(res):
        return True, "answered"
    err, out = ([l.strip() for l in s.splitlines() if l.strip()] for s in (p.stderr, p.stdout))
    said = [l for l in err if l.lower().startswith("error")][:1] or err[-1:] or out[-1:]  # a usage error ends on "try --help"
    errors = res.get("errors")
    return False, ("; ".join(map(str, [errors] if isinstance(errors, str) else _as(list, errors))) or _as(str, res.get("result"))
                   or _as(str, last.get("error", {}).get("message")) or next(iter(said), f"exit {p.returncode}"))

def _grok_events(text):
    """(reply, tools, usage) from `grok -p` events: the last `result` event's reply when it succeeded, the tool_use items of
    `assistant` messages, and its three separate input counts summed; cost is 0.0: Grok runs on the subscription."""
    res, tools = {}, 0
    for ev in _grok_lines(text):
        if ev["type"] == "result":
            res = ev
        elif ev["type"] == "assistant":
            tools += sum(_as(dict, c).get("type") == "tool_use" for c in _as(list, _as(dict, ev.get("message")).get("content")))
    u = _as(dict, res.get("usage"))
    tin = sum(_as(int, u.get(k)) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return _as(str, res.get("result")) if _grok_succeeded(res) else "", tools, {"tokens_in": tin, "tokens_out": _as(int, u.get("output_tokens")), "cost": 0.0}

def grok_dialog(lines):
    """The end of a Grok screen on one line, "" when its last line is not Grok's `Key:action` hints. Grok draws its dialog above its prompt
    box. The hints alone do not prove it is Grok: the caller asks the host which program it is."""
    lines = [ln.strip() for ln in lines if ln.strip()]
    if not lines or not re.search(GROK_HINTS, lines[-1]):
        return ""
    return " / ".join(t for ln in lines[:-1] if (t := ln.removeprefix("❯").strip()) and not set(t) <= set("─━╌-"))[-400:]

HARNESSES = {
    "codex": {"name": "Codex", "kind": "codex", "exe": "codex", "home_env": "CODEX_HOME", "home": "~/.codex", "sigil": "$",
              "session_env": "CODEX_THREAD_ID", "stand_in": "codex",
              "example": "gpt-6.1-sol", "herdr_ready": False, "probe": _codex_probe, "result": _codex_result, "argv": _codex_argv,
              "events": _codex_events, "once": _codex_once,
              "login_check": ("login", "status"), "login": ("login",),
              "login_screens": ("Sign in with ChatGPT", "Finish signing in via your browser"),
              "hooks_file": "hooks.json", "trust_file": "config.toml", "hash": _codex_hash,
              "hooks": (("PreToolUse", "Write|Edit|MultiEdit|NotebookEdit", "guard"), ("PreToolUse", "Bash", "guard"),
                        ("UserPromptSubmit", None, "skillcheck"), ("SessionStart", "compact", "reenter"))},
    "gemini": {},
    "grok": {"name": "Grok", "kind": "grok", "exe": "grok", "home_env": "GROK_HOME", "home": "~/.grok", "sigil": "/",
             "session_env": GROK_SESSION_ENV, "stand_in": "grok", "example": "grok-4.6", "herdr_ready": False, "settle": GROK_SETTLE,
             "env": GROK_ENV, "probe": _grok_probe, "result": _grok_result, "argv": _grok_argv, "events": _grok_events, "once": _grok_once,
             "login_check": ("models",), "login_text": GROK_SIGNED_IN, "login": ("login",), "login_screens": GROK_LOGIN_SCREENS},
    # pi as the engineering manager's CLI: setup links the skill and copies the commands into pi's skills folder. "native": pi's own
    # `pi:<provider/model>` ids and sessions keep their own code path (fc_crew, fc_models), so this row is not a crew harness, and
    # it has no session_env (pi teammates run in pi too, and a variable every pi session sets must not pick a `harnesses` block) and no hooks.
    "pi": {"name": "pi", "native": True, "exe": "pi", "home_env": "PI_CODING_AGENT_DIR", "home": "~/.pi/agent", "sigil": "/skill:"},
}

RESERVED = tuple(k for k, v in HARNESSES.items() if not v.get("native"))


def harness_of(model):
    for key in crew_rows():
        if model == key or (model or "").startswith(key + ":"):
            return key
    return None

def model_id(model):
    key = harness_of(model)
    return (model[len(key) + 1:] or None) if key and model != key else None

def rows():
    return [k for k, v in HARNESSES.items() if v]

def crew_rows():
    """The rows a model id can name: every row but the native ones (pi)."""
    return [k for k in rows() if not HARNESSES[k].get("native")]

def installed():
    return [k for k in rows() if shutil.which(HARNESSES[k]["exe"])]

def detected(env=None):
    """The harness whose session_env names a variable that is set and non-empty in `env` (the process env by default), else
    None: a session started by hand has no flag and no $COMPOSE_HARNESS, so it is read out of its own environment."""
    env = os.environ if env is None else env
    return next((k for k in rows() if HARNESSES[k].get("session_env") and env.get(HARNESSES[k]["session_env"])), None)

def conversation_vars():
    """{program: the variable it names its conversation in, for the commands it runs}: Claude Code's and each harness's."""
    return {"claude": "CLAUDE_CODE_SESSION_ID", **{k: v["session_env"] for k, v in HARNESSES.items() if v.get("session_env")}}

def conversations():
    """{program: id} of the conversations this process runs under, Claude Code's and each harness's, by the variable each program sets
    for the commands it runs. A program started from another one's shell inherits that one's too."""
    return {k: os.environ[v] for k, v in conversation_vars().items() if os.environ.get(v)}

def env(model):
    """What the harness of a model id needs set in its environment ({} for a row without `env` and for no row)."""
    return dict(HARNESSES.get(harness_of(model), {}).get("env", {}))

def home_dir(key):
    row = HARNESSES[key]
    return Path(os.environ.get(row["home_env"]) or os.path.expanduser(row["home"]))

def signed_in(key, env=None):
    """Whether the row's program says it is signed in, asked with `env` over this environment."""
    row = HARNESSES[key]
    text = row.get("login_text")  # a check that exits 0 either way is read, asked twice (it can miss once), and unknown text is not signed in
    kw = {"capture_output": True, "text": True, "errors": "replace"} if text else {}
    for _ in range(2 if text else 1):
        try:
            p = subprocess.run([row["exe"], *row["login_check"]], stdin=subprocess.DEVNULL, timeout=30,
                               env={**os.environ, **row.get("env", {}), **(env or {}), row["home_env"]: str(home_dir(key))}, **kw)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if p.returncode == 0 and (not text or text in (p.stdout + p.stderr).lower()):
            return True
    return False

def login_message(key):
    row, home = HARNESSES[key], home_dir(key)
    if not shutil.which(row["exe"]):  # signed_in is False for this too
        return f"{row['name']} is not installed: there is no `{row['exe']}` on PATH. Install it, then the same crew start again."
    return (f"{row['name']} is not signed in for {row['home_env']}={home}. compose never signs in for you: "
            f"run `{row['home_env']}={home} {row['exe']} {' '.join(row['login'])}` yourself, then the same crew start again.")

def skills_dir(key):
    return home_dir(key) / "skills"

def probe_command(model):
    return HARNESSES[harness_of(model)]["probe"](model_id(model))

def probe_result(model, p):
    return HARNESSES[harness_of(model)]["result"](p)

def crew_argv(model, effort, prompt, skill, cwd, results, work=None, more=(), access=None):
    return HARNESSES[harness_of(model)]["argv"](model_id(model), effort, prompt, skill, cwd, results, work, more, access)

def start_refusal(key, cwd, access=None, results=None):
    """Why a teammate must not start in `cwd`, or None: Codex's sandbox always lets it write there, so unlike an added folder it cannot be left out,
    and one whose `results` folder is left out could never report."""
    if key != "codex" or access == "full":
        return None
    if results is not None and (_own_results(results) is None or fc_accessfile.opens(results)):
        return f"Codex could not write its reports: {results} leads to {Path(results).resolve()}, which is not in this repo or opens the record of how agents may work"
    if cwd is not None and fc_accessfile.opens(cwd):  # None: asked before the folder is made
        return f"Codex could write the record of how agents may work ({fc_accessfile.access_file()}) from {cwd}: start it in a repo's own folder"
    return None

def once_command(model, cwd, prompt, read_only=False, effort=None):
    return HARNESSES[harness_of(model)]["once"](model_id(model), cwd, prompt, read_only, effort)

def once_result(model, p):
    key = harness_of(model)
    reply, tools, usage = HARNESSES[key]["events"](p.stdout)
    if not reply:
        ok, why = HARNESSES[key]["result"](p)  # an exit code alone is not the verdict: Grok fails a turn with exit 0
        if not ok:
            raise RuntimeError(f"{HARNESSES[key]['name']} failed: {why[:300]}")
    fc_core.LEDGER.add(f"{key}-subscription", usage["tokens_in"], usage["tokens_out"], 0.0)
    return None, reply[-1500:], tools, usage

def hook_groups(key, checkout):
    out = {}
    for ev, matcher, sub in HARNESSES[key].get("hooks", ()):
        g = {"hooks": [{"type": "command", "command": f'"{checkout}/bin/compose" {sub}', "timeout": 10}]}
        if matcher:
            g["matcher"] = matcher
        out.setdefault(ev, []).append(g)
    return out
