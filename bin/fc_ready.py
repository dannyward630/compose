"""`compose doctor --json`: what compose finds on this Mac, for the app's setup screen. It prints no key and
makes no paid call. It names the person and the Linear workspace of the Linear connection, and no other account. It changes no
file but one: checking a Linear sign-in may renew it, or find it ended, which writes auth.json."""
import json, os, re, shutil, subprocess, threading, time
from pathlib import Path
import fc_access, fc_accounts, fc_auth, fc_browser, fc_config, fc_core, fc_figmaauth, fc_harness, fc_init, fc_mcp, fc_pi, fc_signin, fc_steps

SIGN_IN_LIMIT = 10  # seconds a program gets to say whether it is signed in
LIMIT = 30  # seconds for the whole report: the app gives up at 45
GRACE = 1  # seconds past LIMIT for a command ended at LIMIT to be reaped and its fact reported


def entry(row, other, ok, detail):
    name, level = row[0], row[3]
    fix, by_person = fc_steps.remedy(row, detail)
    level = "required" if fc_steps.required(row, other) else "designer" if level == "designer" else "optional"
    return {"name": name, "level": level, "ok": ok, "detail": detail, "fix": fix, "by": "you" if by_person else "setup"}

def step(row, checkout, other):
    try:
        ok, detail = fc_steps.check(row, checkout)
    except Exception:  # one check that raises or times out must not cost the screen every other row
        return entry(row, other, False, fc_steps.NO_ANSWER)
    return entry(row, other, ok, "" if row[5] == "key" else detail)

def begin(fallback, fn, *args):
    """Start fn(*args) and return a call that gives its value, or `fallback` when it raised or had not answered by the deadline.
    The thread is a daemon: a pool's threads are joined at exit, so one stuck request would keep the process alive."""
    box = []
    def run():
        try:
            box.append(fn(*args))
        except Exception:
            pass
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    def get():
        thread.join(max(0, fc_core.DEADLINE + GRACE - time.monotonic()))
        return box[0] if box else fallback
    return get

def ask(argv, env=None):
    """The finished process, its output captured and its stdin closed; None when it did not answer."""
    try:
        return fc_core.sh(argv, Path.home(), timeout=SIGN_IN_LIMIT, check=False, env=env)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None

def claude_signed_in():
    usage = ask(["claude", "auth", "--help"])  # a claude without `auth` would take `auth status` as a prompt, which is paid
    if usage is None or not re.search(r"(?m)^Usage: claude auth\b", usage.stdout):
        return None
    p = ask(["claude", "auth", "status"])
    try:
        return json.loads(p.stdout)["loggedIn"] is True
    except (AttributeError, ValueError, KeyError, TypeError):
        return None

def codex_signed_in():
    p = ask(["codex", "login", "status"], {**os.environ, "CODEX_HOME": str(fc_harness.home_dir("codex"))})
    if p is None:
        return None
    if p.returncode == 0:
        return True
    return False if "not logged in" in (p.stdout + p.stderr).lower() else None  # any other failure says nothing about the sign-in

def grok_signed_in():
    env = {**os.environ, **fc_harness.env("grok"), **fc_accounts.blanks("grok"), "GROK_HOME": str(fc_harness.home_dir("grok"))}
    for _ in range(2):  # it exits 0 either way, and an expired token says signed out once while it is refreshed
        p = ask(["grok", "models"], env)
        if p is None:
            return None
        said = (p.stdout + p.stderr).lower()
        if p.returncode == 0 and fc_harness.GROK_SIGNED_IN in said:
            return True
        if fc_harness.GROK_SIGNED_OUT not in said:
            return None
    return False

def pi_signed_in():
    """pi's auth.json has an entry per provider; only whether there is one is read."""
    try:
        auth = json.loads(fc_pi.PI_AUTH.read_text())
    except (OSError, ValueError):
        return False
    return isinstance(auth, dict) and bool(auth)

def figma():
    """Whether Claude Code can draw in Figma: `ok`, `signed_out`, `missing` (no plugin and no claude.ai connector), or `unchecked`.
    The connector stands in for the plugin; it is asked about only when the plugin is not signed in, because that makes Claude Code look at
    every server it has."""
    states = lambda p: fc_mcp.server_states(line.strip() for line in p.stdout.splitlines())
    p = ask(["claude", "mcp", "get", fc_figmaauth.PLUGIN])
    if p is None:
        return "unchecked"
    status = states(p).get("Status")
    if status == "connected":
        return "ok"
    if status == "needs authentication":
        state = "signed_out"
    elif "No MCP server named" in p.stdout + p.stderr:
        state = "missing"
    else:
        return "unchecked"
    p = ask(["claude", "--settings", fc_figmaauth.DENY_PLUGIN, "mcp", "list"])
    return "ok" if p and states(p).get(fc_figmaauth.CONNECTOR) == "connected" else state

def tailscale():
    if not shutil.which("tailscale"):
        return {"state": "missing", "macs": []}
    status = fc_browser.tailscale_status()
    if status.get("BackendState") != "Running":
        return {"state": "off", "macs": []}
    return {"state": "on", "macs": [{"name": m["name"], "online": m["online"]} for m in fc_browser.tailnet_macs(status)]}

def account(kind, state, reply):
    """How the workspace is connected to `kind`, from auth.json as it is after the check that gave `state` and `reply`: that check may
    have renewed or ended the sign-in."""
    auth = fc_auth.read_auth(fc_config.AUTH_PATH)
    how, holder, value = fc_auth.held(auth, fc_config.WORKSPACE, kind) or (None, None, None)
    record = value if how == "link" else {}
    needs = how == "link" and (not record.get("access") or state == "rejected")
    def name(*path):
        found = reply if how else None
        for part in path:
            found = found.get(part) if isinstance(found, dict) else None
        return fc_signin.plain(found) or None
    return {"kind": how, "signed_in": how == "link" and not needs, "needs_sign_in": needs,
            "lost_at": None if record.get("access") else record.get("lost_at"), "workspace": holder,
            "as": name("data", "viewer", "name"), "org": name("data", "viewer", "organization", "name")}

def report():
    """The JSON object, within LIMIT seconds. The checks run side by side, and each has a fallback for when it fails or is late."""
    fc_core.DEADLINE = time.monotonic() + LIMIT
    try:
        checkout = Path(__file__).resolve().parents[1]
        other = begin(None, fc_steps.other_harness, checkout)()
        rows = [r for r in fc_init.step_rows() if not r[0].startswith("local provider ")]  # pinging one is not this screen's business
        steps = [begin(entry(r, other, False, "did not answer"), step, r, checkout, other) for r in rows]
        checks = {k: begin(("unchecked", None, {}), fc_init.check_key, k) for k in ("openrouter", "linear")}
        agents = []
        for key, name, signed_in in (("claude", "Claude Code", claude_signed_in), ("codex", "Codex", codex_signed_in),
                                    ("grok", "Grok", grok_signed_in), ("pi", "pi", pi_signed_in)):
            installed = bool(shutil.which(key))
            agents.append((key, name, installed, begin(None, signed_in) if installed else lambda: None))
        tail = begin({"state": "off", "macs": []}, tailscale)
        host = begin((None, "error"), fc_browser.browser_state)
        access = begin(None, fc_access.show)
        drawing = begin("unchecked", figma)
        checked = {k: get() for k, get in checks.items()}
        return {"workspace": fc_config.WORKSPACE,
                "access": access(),
                "key_forms": True,  # this compose has `compose key` and `compose setup --no-keys`
                "steps": [get() for get in steps],
                "keys": {k: state for k, (state, _, _) in checked.items()},
                "accounts": {k: account(k, state, reply) for k, (state, _, reply) in checked.items()},
                "agents": [{"id": key, "name": name, "installed": installed, "signed_in": get()} for key, name, installed, get in agents],
                "figma": drawing(),
                "tailscale": tail(),
                "browser_host": dict(zip(("machine", "state"), host()))}
    finally:
        fc_core.DEADLINE = None

def cmd_doctor(a):
    if not getattr(a, "json", False):
        return fc_init.cmd_doctor(a)
    print(json.dumps(report()), flush=True)
