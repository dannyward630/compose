"""Key presence (never values), and saving entered keys."""
import os
from pathlib import Path
import fc_core, fc_auth, fc_config, fc_prompt, fc_signlinear, fc_signopenrouter


def key_status(auth, workspace, framelink_env):
    """{"openrouter": bool, "linear": bool, "figma": bool}: whether a non-empty key is set, or for Linear a sign-in held."""
    keys = {"openrouter": bool(fc_auth.held(auth, workspace, "openrouter")), "linear": bool(fc_signlinear.token(auth, workspace))}
    try:
        lines = Path(framelink_env).read_text().splitlines()
    except OSError:
        lines = []
    keys["figma"] = any(line.startswith("FIGMA_API_KEY=") and line[len("FIGMA_API_KEY="):].strip() for line in lines)
    return keys

def save_key(kind, value, workspace, framelink_env):
    """Store one entered key (auth.json at fc_config.AUTH_PATH, or FIGMA_API_KEY in framelink_env); a line naming it, never its value."""
    if not value:
        return skipped_line(kind, workspace)
    if kind == "figma":
        env = Path(framelink_env)
        kept = [line for line in env.read_text().splitlines() if not line.startswith("FIGMA_API_KEY=")] if env.exists() else []
        env.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(env.parent, 0o700)  # the file is made with the default mode, and stays so when compose is killed before the chmod below
        fc_core.atomic_write(env, "\n".join([*kept, f"FIGMA_API_KEY={value}"]) + "\n", keep_secrets=True)
        os.chmod(env, 0o600)
        return "Figma token saved to the Framelink env file"
    left = fc_signopenrouter.left_by_pasting(fc_config.AUTH_PATH, workspace, kind, value)
    fc_signlinear.set_key(fc_config.AUTH_PATH, workspace, kind, value)
    return f"{kind} key saved to auth.json for workspace {workspace}" + ("." + left if left else "")

def skipped_line(kind, workspace):
    """What stops working without the key of kind, and the command to set it later."""
    later = f"pbpaste | compose workspace key {workspace}"
    if kind == "openrouter":
        return (f"No OpenRouter key: without it run and verify have no model, and Jev cannot check your code. Add one later:\n"
                f"  {later}\n"
                f"or sign in to OpenRouter in the browser:\n"
                f"  compose workspace connect {workspace}")
    if kind == "linear":
        return (f"No Linear key: without it compose linear, sync, and the CLI's Linear moves cannot run. Add one later:\n"
                f"  {later} --linear")
    if kind == "figma":
        return ("No Figma token: without it the designer cannot build your designs. Add one later, on a terminal:\n"
                "  compose setup")

KEYS = (("openrouter", "OpenRouter key", "required", "openrouter.ai/keys"),
        ("linear", "Linear key", "required", "linear.app/settings/api"),
        ("figma", "Figma token", "optional", "Figma settings, personal access tokens"))

def ask_keys(workspace, framelink_env, designer, dry=False):
    """Ask for each key with hidden input after the steps; returns the kinds saved, in order."""
    auth = fc_auth.read_auth(fc_config.AUTH_PATH)
    set_ = key_status(auth, workspace, framelink_env)
    fc_prompt.note(f"Keys for workspace {workspace}", [])
    saved = []
    for kind, label, mark, hint in KEYS:
        if kind == "figma" and not designer:
            continue
        print(f"│  {label} ({mark}), from {hint} [{'signed in' if fc_auth.browser_key(auth, workspace, kind) else 'set' if set_[kind] else 'not set'}]")
        while True:
            value = fc_prompt.password(f"{label} (Enter keeps it)" if set_[kind] else f"{label} (Enter skips)")
            if value:
                if dry:
                    what = "the Figma token" if kind == "figma" else f"{kind} key"
                    print(f"│  would save {what} to {fc_core.tilde(str(framelink_env if kind == 'figma' else fc_config.AUTH_PATH))}")
                else:
                    print("│  " + save_key(kind, value, workspace, framelink_env))
                saved.append(kind)
                break
            if set_[kind] or mark == "optional":
                break
            for line in skipped_line(kind, workspace).splitlines():
                print("│  " + line)
            if fc_prompt.confirm("Continue without it?", False):
                break
    return saved
