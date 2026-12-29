"""~/.compose/auth.json, the one secured store for every key: {"workspaces": {"default": {"openrouter": ..., "linear": ...},
"<name>": {...}}}, every value there a text. A browser sign-in is under "oauth", by workspace and kind. File mode 600 in a
700 directory, every write under one lock (change). Paths are passed in; this module never imports fc_config."""
import contextlib, copy, fcntl, hashlib, json, os, sys, threading, time
from pathlib import Path
import fc_core

LOCK_SECONDS = 60


class Busy(TimeoutError):
    """Another command held the lock for LOCK_SECONDS; the text is one plain sentence."""


def read_auth(path):
    """auth.json parsed, or {} when the file is missing."""
    path = Path(path)
    return json.loads(path.read_text()) if path.exists() else {}

def write_auth(path, data):
    """Write data atomically (fc_core.atomic_write), the file at mode 600 and its directory at 700."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fc_core.atomic_write(path, json.dumps(data), keep_secrets=True)  # the one file that holds the keys
    os.chmod(path, 0o600)

@contextlib.contextmanager
def change(path):
    """The auth.json at path, read under its lock, to change in place; written when the block ends without an exception and changed it.
    Not reentrant: set_key inside the block waits for itself. Busy (a TimeoutError) when another command holds the lock too long."""
    path, until = Path(path), time.monotonic() + LOCK_SECONDS
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    with os.fdopen(os.open(path.with_name(path.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600), "r+") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until or not threading.main_thread().is_alive():  # a process that is ending waits for no lock
                    raise Busy("Another compose command is still changing the saved keys. Try again in a minute.") from None
                time.sleep(0.05)
        data = read_auth(path)
        before = copy.deepcopy(data)
        yield data
        if data != before:
            write_auth(path, data)
        elif path.exists():
            os.chmod(path, 0o600)

@contextlib.contextmanager
def busy_exits():
    """Around a command: Busy ends it with its sentence instead of a traceback."""
    try:
        yield
    except Busy as e:
        sys.exit(str(e))

def held(auth, workspace, kind):
    """(how, holder, value) of what workspace uses for kind, else None. how: "link" (a browser sign-in) or "key" (a pasted one). holder:
    the workspace it is stored for, its own before the default's, a lost sign-in too. value: the key, or the sign-in's record."""
    for ws in dict.fromkeys((workspace, "default")):
        key = auth.get("workspaces", {}).get(ws, {}).get(kind)
        record = auth.get("oauth", {}).get(ws, {}).get(kind) or {}
        if key:
            return "key", ws, key
        if key == "" and kind == "openrouter":  # an empty key of its own: the default's account is never billed for it
            return None
        if record.get("access") or record.get("lost_at"):  # else only a registration
            return "link", ws, record
    return None

def workspace_key(auth, workspace, kind):
    """The key of kind (openrouter, linear, provider:<name>) for workspace, else the default workspace's, else None."""
    spaces = auth.get("workspaces", {})
    return spaces.get(workspace, {}).get(kind) or spaces.get("default", {}).get(kind)

def put_key(auth, workspace, kind, value):
    """Put one key into auth, in place of the workspace's sign-in of that kind."""
    auth.setdefault("workspaces", {}).setdefault(workspace, {})[kind] = value
    auth.get("oauth", {}).get(workspace, {}).pop(kind, None)

def mark_browser(auth, workspace, kind):
    """Note that the key of kind `workspace` holds came from a browser sign-in: by its hash, so that it is never said of another key,
    whichever compose stored that one. The note is beside the keys, since every reader takes each value under "workspaces" for a key."""
    key = auth["workspaces"][workspace][kind]
    auth.setdefault("oauth", {}).setdefault(workspace, {})[kind] = {"key_sha256": hashlib.sha256(key.encode()).hexdigest()}

def browser_key(auth, workspace, kind):
    """The workspace that holds the key of kind `workspace` uses, when that very key came from a browser sign-in (mark_browser), else None."""
    how, holder, key = held(auth, workspace, kind) or (None, None, None)
    note = (auth.get("oauth", {}).get(holder, {}).get(kind) or {}).get("key_sha256") if how == "key" else None
    return holder if note and note == hashlib.sha256(key.encode()).hexdigest() else None

def set_key(path, workspace, kind, value):
    """Store one key in the auth.json at path in place of the workspace's sign-in of that kind, keeping every other entry."""
    with change(path) as auth:
        put_key(auth, workspace, kind, value)

def read_config(path):
    """The settings in the config.json at `path`, {} when there is none. One that holds no JSON object is a ValueError, as one that does not parse is."""
    cfg = json.loads(Path(path).read_text()) if Path(path).exists() else {}
    if not isinstance(cfg, dict):
        raise ValueError("it holds no JSON object")
    return cfg

def refuse_damaged(path):
    """Exit with one line naming the config.json at `path` when it does not parse or holds no JSON object. It stays as it is: it may be mended by hand."""
    try:
        read_config(path)
    except ValueError as e:
        sys.exit(f"{path} cannot be read: {e}. Fix the file, or move it away to start with no settings")

def old_keys(config_path, env_path):
    """[(name, path)] for every key still in config.json or .env: name is where it sits in that file, never its value."""
    config_path, env_path, found = Path(config_path), Path(env_path), []
    if config_path.exists():
        cfg = read_config(config_path)
        found += [(k, config_path) for k in ("openrouter_api_key", "linear_api_key") if k in cfg]
        for name, ws in cfg.get("workspaces", {}).items():
            found += [(f"workspaces.{name}.{k}", config_path) for k in ("openrouter_api_key", "linear_api_key") if k in ws]
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            name = line.split("=", 1)[0].strip()
            if name == "TEXT_MODEL_API_KEY":
                found.append((name, env_path))
    return found

def _moved(config_path, env_path, auth):
    """(cfg, env text, lines): config.json and .env without the old keys that go into auth, which is changed in place; None for a
    file that stays as it is. Nothing is written."""
    cfg = read_config(config_path)
    env_lines = env_path.read_text().splitlines(keepends=True) if env_path.exists() else []
    lines, dirty_cfg = [], False

    def store(workspace, kind, value, name, path):
        """Claim the slot for value unless a different key already holds it; True when name is recorded as moved out."""
        found = held(auth, workspace, kind)
        own = found[2] if found and found[1] == workspace else None  # a sign-in's record equals no key: it stays, and so does the old key
        if own and own != value:
            return False
        if not own:
            put_key(auth, workspace, kind, value)
        lines.append(f"{name} out of {path}")
        return True

    for k, kind in (("openrouter_api_key", "openrouter"), ("linear_api_key", "linear")):
        if k in cfg and store("default", kind, cfg[k], k, config_path):
            del cfg[k]
            dirty_cfg = True
    for name, ws in cfg.get("workspaces", {}).items():
        for k, kind in (("openrouter_api_key", "openrouter"), ("linear_api_key", "linear")):
            if k in ws and store(name, kind, ws[k], f"workspaces.{name}.{k}", config_path):
                del ws[k]
                dirty_cfg = True
    new_env, env_dirty = [], False
    for line in env_lines:
        name = line.split("=", 1)[0].strip()
        if name == "TEXT_MODEL_API_KEY":
            if store("default", "openrouter", line.partition("=")[2].strip(), name, env_path):
                env_dirty = True
                continue
        new_env.append(line)
    return cfg if dirty_cfg else None, "".join(new_env) if env_dirty else None, lines

def move_keys(config_path, env_path, auth_path):
    """Move every old key into auth.json and out of config.json and .env; one line per key moved, never a value.
    The first key moved for a slot wins (or the key or sign-in auth.json already holds): an old key equal to its slot's key is
    removed with its line, one that differs stays exactly where it is with no line, so old_keys and doctor still see it."""
    config_path, env_path = Path(config_path), Path(env_path)
    if not _moved(config_path, env_path, read_auth(auth_path))[2]:  # nearly every command: no lock, no write
        return []
    with change(auth_path) as auth:  # looked at again: a sign-in may have been saved since
        cfg, env, lines = _moved(config_path, env_path, auth)
    if env is not None:
        fc_core.atomic_write(env_path, env, keep_secrets=True)  # the user's own lines stay as they are
    if cfg is not None:
        fc_core.atomic_write(config_path, json.dumps(cfg, indent=2) + "\n", keep_secrets=True)
        os.chmod(config_path, 0o600)
    return lines
