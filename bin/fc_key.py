"""`compose key openrouter|linear|figma`: take one key from stdin, ask its service about it, and save it only when it works. The last line
of stderr is one sentence for a person, and no output holds the key or a part of it, or the text of an error: http.client quotes a header it refuses."""
import json, re, shutil, sys
from pathlib import Path
import fc_auth, fc_config, fc_core, fc_figmaplan, fc_init, fc_keys, fc_signin, fc_signopenrouter, fc_steprun, fc_steps


SERVICES = {"openrouter": ("OpenRouter", "key"), "linear": ("Linear", "key"), "figma": ("Figma", "token")}
NO_FILE = "0" * 22  # an id that is no file: reading it needs just the permission that reading takes

FRAMELINK_LIMIT = 60  # seconds `claude mcp add` gets: a person is waiting


def figma_state(token):
    """check_key's word for a Figma token, or `no_scope` when it may not read files."""
    status, out = fc_signin.request(f"{fc_figmaplan.FIGMA_API}/files/{NO_FILE}?depth=1", headers={"X-Figma-Token": token})
    if status in (200, 404):
        return "ok"
    if status == 403 and "scope" in json.dumps(out).lower():
        return "no_scope"
    return "rejected" if status in (401, 403) else "unchecked"

def key_state(kind, key):
    """`ok`, `no_credit`, `rejected`, `no_scope`, or `unchecked`, which is every call that raised too."""
    try:
        if kind == "figma":
            return figma_state(key)
        state, _, reply = fc_init.check_key(kind, key)
        if state == "ok" and not reply.get("data"):  # a 200 with an error in it, or with nothing, proves no key
            return "unchecked"
        return state
    except Exception:
        return "unchecked"

def cmd_key(a):
    if len(a.kind) != 1 or a.kind[0] not in SERVICES:
        sys.exit("usage: compose key openrouter|linear|figma, with the key on stdin")
    kind = a.kind[0]
    service, word = SERVICES[kind]
    if sys.stdin.isatty():
        sys.exit(f"compose key never asks for the {word}, it reads a pipe: pbpaste | compose key {kind}")
    workspace = fc_config.settings(fc_config.read_config())[0]
    typed = sys.stdin.buffer.read().strip()
    if not re.fullmatch(rb"[!-~]{1,4096}", typed):
        sys.exit(f"That does not look like a {word}. Copy it again. Nothing was saved.")
    key = typed.decode("ascii")
    state = key_state(kind, key)
    if state == "rejected":
        sys.exit(f"{service} turned this {word} away. Nothing was saved.")
    if state == "no_scope":
        sys.exit("This token may not read files. Make one that may read file content. Nothing was saved.")
    if state not in ("ok", "no_credit"):
        sys.exit(f"{service} did not answer, so nothing was saved. Try again in a moment.")
    try:
        left = fc_signopenrouter.left_by_pasting(fc_config.AUTH_PATH, workspace, kind, key)
        fc_keys.save_key(kind, key, workspace, fc_steps.FRAMELINK_ENV)
    except fc_auth.Busy as e:
        sys.exit(str(e))
    except Exception:  # a file that is not the person's to write, or that is damaged
        path = fc_steps.FRAMELINK_ENV if kind == "figma" else fc_config.AUTH_PATH
        sys.exit(f"The {word} works, but Compose could not save it: check that {fc_core.tilde(str(path))} is yours to write and not damaged.")
    if kind == "figma":
        row = next(r for r in fc_steps.STEPS if r[0] == "framelink-figma")
        try:
            state = fc_steprun.run_step(row, Path(__file__).resolve().parents[1], False, shutil.which("claude") is not None, False, limit=FRAMELINK_LIMIT)[0]
        except Exception:  # it took too long, or Claude Code's own settings cannot be read
            state = "failed"
        if state not in ("ok", "done"):
            return print("The token works and is saved, but Claude Code could not add Framelink, which reads the files.", file=sys.stderr)  # exit 0: the token is saved, and the app shows 1 as a refusal
    print(f"Saved. The {word} works" + (", but it has no credit left." if state == "no_credit" else ".") + left, file=sys.stderr)
