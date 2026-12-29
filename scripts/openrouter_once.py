#!/usr/bin/env python3
"""The one real try of the browser sign-in to OpenRouter, run by hand with its owner at the page:
    python3 scripts/openrouter_once.py
compose's own `connect` in a throwaway home, one request about the key itself (no model call), what `doctor --json` says there, and
`disconnect`. It prints lines of passed or FAILED, never the key or anything OpenRouter says of it, and reads nothing of the real ~/.compose."""
import argparse, contextlib, io, json, os, re, shutil, signal, subprocess, sys, tempfile
from pathlib import Path

BIN = Path(__file__).resolve().parents[1] / "bin"
KEY_INFO = "https://openrouter.ai/api/v1/key"
SIGNALS = signal.SIGINT, signal.SIGTERM, signal.SIGHUP


def stop(*_):
    raise KeyboardInterrupt

def say(ok, what, why=""):
    print(("passed: " if ok else "FAILED: ") + what + (f" ({why})" if why and not ok else ""), flush=True)
    return ok

def workspace(action):
    """(whether `compose workspace <action> default` worked, its words without the name of the key)."""
    import fc_config, fc_core
    ok = True
    with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
        try:
            fc_config.cmd_workspace(argparse.Namespace(name=action, target="default", linear=False, provider=None))
        except SystemExit as e:
            ok = print(e.code) if isinstance(e.code, str) else False
    text = re.sub(r' ?"[^"]*"', "", " ".join(out.getvalue().split()))
    return ok is True, "words that hold a secret" if any(s in text for s in fc_core.SECRET_VALUES) else text

def doctor():
    """The report of `compose doctor --json` in the throwaway home, with nothing else of the shell's environment. The PATH holds no agent, so none is started."""
    p = subprocess.run([sys.executable, str(BIN / "compose"), "doctor", "--json"], capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL,
                       cwd=os.environ["HOME"], env={**{k: os.environ[k] for k in ("HOME", "TMPDIR", "LANG", "COMPOSE_CONFIG") if k in os.environ}, "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})
    return json.loads(p.stdout)

def work(real_home):
    """Whether every step passed."""
    import fc_auth, fc_config, fc_signin
    open_page = fc_signin.open_page

    def opened(url):  # a browser that `open` starts gets this environment: with the throwaway home it would start as a new one
        away = os.environ["HOME"]
        os.environ["HOME"] = real_home
        try:
            open_page(url)
        finally:
            os.environ["HOME"] = away

    fc_signin.open_page = opened
    print("OpenRouter's page opens now. It may name 127.0.0.1 and a port, not Compose: that is this script. Allow it.", flush=True)
    ok, why = workspace("connect")
    if not say(ok, "compose signed in and stored a key", why):
        return False
    try:
        key = fc_auth.read_auth(fc_config.AUTH_PATH)["workspaces"]["default"]["openrouter"]
        status, out = fc_signin.request(KEY_INFO, headers={"Authorization": "Bearer " + key})
        ok = say(status == 200 and isinstance(out.get("data"), dict), "OpenRouter takes the key", f"HTTP {status}")
        report = doctor()
        account, wanted = report["accounts"]["openrouter"], {"kind": "link", "signed_in": True, "needs_sign_in": False, "lost_at": None, "workspace": "default", "can_sign_in": True}
        ok &= say(all(account.get(k, "missing") == v for k, v in wanted.items()), "doctor --json says it is signed in", "not as agreed: " + ", ".join(k for k, v in wanted.items() if account.get(k, "missing") != v))
        ok &= say(report["keys"]["openrouter"] in ("ok", "no_credit"), "doctor --json could check the key", "it could not")
        gone, why = workspace("disconnect")
        return say(gone and key not in fc_config.AUTH_PATH.read_text(), "disconnect removed the key here", why) and ok
    finally:
        print("The key still exists at OpenRouter: delete it at openrouter.ai/settings/keys, named \"Compose (default)\" unless you changed that.", flush=True)

def main():
    real_home, ok, home = os.environ["HOME"], False, None
    try:
        for s in SIGNALS:
            signal.signal(s, stop)
        home = tempfile.mkdtemp(prefix="openrouter-once-")
        for name in [n for n in os.environ if re.search("KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH|CONFIG_CONTENT|^COMPOSE_|^TEXT_MODEL", n, re.I)]:
            del os.environ[name]
        os.environ.update(HOME=home, COMPOSE_CONFIG=str(Path(home, ".compose", "config.json")))
        sys.path.insert(0, str(BIN))
        ok = work(real_home)
    except KeyboardInterrupt:
        say(False, "stopped")
    except Exception as e:  # noqa: BLE001  a traceback could show a value
        say(False, f"this did not work: {type(e).__name__}")
    finally:
        for s in SIGNALS:
            signal.signal(s, signal.SIG_IGN)
        if home:
            shutil.rmtree(home, ignore_errors=True)
            ok = say(not os.path.exists(home), "the throwaway home is gone") and ok
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
