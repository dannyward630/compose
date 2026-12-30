"""`compose access`: how agents work on this Mac and the folders the person trusts, both in one record (fc_accessfile)."""
from __future__ import annotations  # the X | None annotations on /usr/bin/python3 3.9
import contextlib, fcntl, json, os, sys, time
from pathlib import Path
import fc_accessfile, fc_accounts, fc_core, fc_config, fc_claude


def _old():
    """(the config when it has an old `access` key, else None; the old trusted.json when there is one, else None). Neither is ever read
    for what it says: an agent can write that folder, so it could have planted them."""
    try:
        cfg = fc_config.read_config()
    except (OSError, ValueError):
        cfg = None
    trusted = fc_config.CONFIG_PATH.with_name("trusted.json")
    return cfg if isinstance(cfg, dict) and "access" in cfg else None, trusted if trusted.exists() else None

def _claude_file(folder, path):
    """Whether Claude Code's .claude.json `path` is there, refusing one compose cannot write `folder`'s trust into: it is named, never called busy."""
    if not path.exists():
        return False
    try:
        projects = json.loads(path.read_text()).get("projects")
        entry = (projects if projects is not None else {}).get(str(folder))
        (entry if entry is not None else {}).get("hasTrustDialogAccepted")
    except (ValueError, AttributeError):
        raise ValueError(f"{path} is not what Claude Code writes there: fix it, then try again.")
    return True

def _files(entry):
    """The files compose wrote this folder's trust into. A record from before they were kept means the one in the home folder."""
    return entry.get("files", [str(Path.home() / ".claude.json")]) if entry.get("wrote") else []

def _account_files():
    """The .claude.json of each Claude Code account the person added."""
    return [fc_accounts.home(r["id"]) / ".claude.json" for r in fc_accounts.accounts() if r["program"] == "claude"]

def _save(record):
    fc_core.atomic_write(fc_accessfile.access_file(), json.dumps(record, indent=2) + "\n", keep_secrets=True)  # a path is kept exactly

@contextlib.contextmanager
def _locked():
    """Held over a read and the write after it, so two commands at once lose no record."""
    path = fc_accessfile.access_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name("access.json.lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield

def _spelled(path):
    """`path` as the disk spells it: a Mac finds a folder typed in any case, and Claude Code keys its trust by the real name."""
    if not hasattr(fcntl, "F_GETPATH"):
        return path
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return path
    try:
        return Path(os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0")[0]))
    finally:
        os.close(fd)

def _resolve(folder):
    if not str(folder):  # Path("") is the current folder, which nobody named
        raise ValueError("Name a folder.")
    try:
        asked = _spelled(Path(folder).expanduser().resolve())
    except RuntimeError:  # ~name of nobody on this Mac
        raise ValueError(f"There is no folder {folder}.")
    return asked, _spelled(fc_core.main_checkout(asked))

def _problem(asked, main):
    """Why `asked` can never be trusted, or None. samefile, since this Mac's paths ignore case."""
    home = Path.home().resolve()
    if not asked.is_dir():
        return f"There is no folder {asked}."
    above = lambda p: any(p.samefile(h) for h in (home, *home.parents))
    if above(asked):
        return "Pick a folder inside your home folder."
    if main.samefile(home):
        return f"{asked} belongs to a repo in your home folder, which Claude Code never remembers. Pick a folder that is a repo of its own."
    return "Pick a folder inside your home folder." if above(main) else None

def set_level(level):
    fc_accounts._persons_own()
    if level not in fc_accessfile.LEVELS:
        raise ValueError(f'access is "full" or "checked", not {level!r}.')
    with _locked():
        _save({**fc_accessfile.read(), "level": level})
    cfg = _old()[0]
    with contextlib.suppress(OSError):  # the choice is made: an old record that stays counts for nothing, and `show` still names it
        if cfg:
            fc_config.write_config({k: v for k, v in cfg.items() if k != "access"})
        for name in ("trusted.json", "trusted.json.lock"):
            fc_config.CONFIG_PATH.with_name(name).unlink(missing_ok=True)

def trust(folder):
    fc_accounts._persons_own()
    asked, main = _resolve(folder)
    if problem := _problem(asked, main):
        raise ValueError(problem)
    with _locked():
        record = fc_accessfile.read()  # before Claude Code's file is written: an unreadable record must not leave a trust nobody can take back
        records = record["folders"]
        files, added = _files(records.get(str(main), {})), []
        try:
            for file in dict.fromkeys((fc_claude.state_file(), *_account_files())):
                if _claude_file(main, file) and not fc_claude.claude_trusted(main, file):
                    if not fc_claude.keep_trust(main, file=file):
                        raise ValueError(f"Claude Code's settings were busy, so {main} was not trusted. Try again.")
                    added.append(file)
            files = list(dict.fromkeys([*files, *map(str, added)]))
            records[str(main)] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "wrote": bool(files), "files": files}
            _save(record)
        except (OSError, ValueError) as e:
            if left := [str(f) for f in added if not fc_claude.keep_trust(main, yes=False, file=f)]:  # a trust with no record could never be taken back
                raise ValueError(f"compose could not record {main} ({e}) or take the trust back, so it is still trusted in {' and '.join(left)}.")
            raise

def untrust(folder):
    fc_accounts._persons_own()
    asked, main = _resolve(folder)
    with _locked():
        record = fc_accessfile.read()
        records = record["folders"]
        # the path as given first: a recorded folder may since be gone, renamed in case, or part of another repo
        given = str(Path(folder).expanduser().absolute())  # not abspath: it drops `link/..` without following the link
        key = next((k for k in (given, str(asked), str(main)) if k in records), None)
        if key is None:
            raise ValueError(f"compose has no record of trusting {main}.")
        files, later, damaged = _files(records[key]), [], None  # where trust wrote it, whatever $CLAUDE_CONFIG_DIR says now
        try:
            later = _account_files() if files else []  # an account made since then began with a copy of it
        except ValueError as e:
            damaged = e
        for file in dict.fromkeys(map(Path, [*files, *later])):
            if _claude_file(key, file) and not fc_claude.keep_trust(key, yes=False, file=file):
                raise ValueError(f"Claude Code's settings were busy, so {key} is still trusted. Try again.")
        if damaged:  # the record stays, so that the same command can finish: an account it could not find may still hold the trust
            raise ValueError(f"{key} is no longer trusted in {' and '.join(files)}, but an account you added may still trust it. {damaged} Then run the same command again.")
        del records[key]
        _save(record)
    return key

def show(folder=None):
    record = fc_accessfile.read()
    chosen, records = record["level"], record["folders"]
    out = {"level": chosen or fc_config.ACCESS_DEFAULT, "chosen": chosen is not None,
           "folders": [{"path": p, "at": r["at"]} for p, r in records.items()]}
    if folder is not None:
        asked, main = _resolve(folder)
        out["folder"] = {"path": str(main), "trusted": str(main) in records or bool(asked.is_dir() and fc_claude.claude_trusted(main)),
                         "problem": _problem(asked, main)}
    return out

def cmd_access(a):
    if (a.action == "show") != (a.value is None):
        sys.exit("usage: compose access show [--json] [--folder <path>] | set full|checked | trust <folder> | untrust <folder>")
    try:
        if a.action == "show":
            out = show(a.folder)
            cfg, trusted = _old()
            if old := [*([f"`access` in {fc_config.CONFIG_PATH}"] if cfg else []), *([str(trusted)] if trusted else [])]:
                print(f"An old record, {' and '.join(old)}, counts for nothing: agents can write there. `compose access set` removes it.", file=sys.stderr)
            print(json.dumps(out))
        elif a.action == "set":
            set_level(a.value)
            print(f"access is {a.value}")
        elif a.action == "trust":
            trust(a.value)
            print(f"trusted: {_resolve(a.value)[1]}")
        else:
            print(f"no longer trusted by compose: {untrust(a.value)}")
        if a.action in ("show", "set") and fc_accessfile.level() != fc_accessfile.read()["level"]:
            print(f"HOME ({Path.home()}) is not your account's own home folder, so `full` does not count here when teammates start.", file=sys.stderr)
    except (ValueError, OSError) as e:
        sys.exit(str(e))
