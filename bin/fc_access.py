"""`compose access`: how agents work on this Mac (the config's `access`) and the folders the person trusts (trusted.json beside it)."""
from __future__ import annotations  # the X | None annotations on /usr/bin/python3 3.9
import contextlib, fcntl, json, os, sys, time
from pathlib import Path
import fc_core, fc_config, fc_claude


def _records_path():
    return fc_config.CONFIG_PATH.parent / "trusted.json"

def _records():
    """{folder: {"at": ..., "wrote": ...}}; `wrote` says compose wrote Claude Code's entry, so only then is it taken back."""
    path = _records_path()
    if not path.exists():
        return {}
    try:
        records = json.loads(path.read_text())["folders"]
        if all(isinstance(r, dict) and {"at", "wrote"} <= r.keys() for r in records.values()):
            return records
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    raise ValueError(f"{path} is not what compose wrote there: fix it or delete it.")

def _config():
    try:
        if isinstance(cfg := fc_config.read_config(), dict):
            return cfg
    except ValueError:
        pass
    raise ValueError(f"{fc_config.CONFIG_PATH} is not a JSON object: fix it, then try again.")

def _claude_file(folder):
    """Whether there is a ~/.claude.json, refusing one compose cannot write `folder`'s trust into: it is named, never called busy."""
    path = Path.home() / ".claude.json"
    if not path.exists():
        return False
    try:
        projects = json.loads(path.read_text()).get("projects")
        entry = (projects if projects is not None else {}).get(str(folder))
        (entry if entry is not None else {}).get("hasTrustDialogAccepted")
    except (ValueError, AttributeError):
        raise ValueError(f"{path} is not what Claude Code writes there: fix it, then try again.")
    return True

def _save(records):
    fc_core.atomic_write(_records_path(), json.dumps({"folders": records}, indent=2) + "\n", keep_secrets=True)  # a path is kept exactly

@contextlib.contextmanager
def _locked():
    """Held over a read and the write after it, so two commands at once lose no record."""
    _records_path().parent.mkdir(parents=True, exist_ok=True)
    with open(_records_path().with_name("trusted.json.lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield

def _persons_own():
    # session_harness leaves pi out on purpose (its variable must not pick a `harnesses` block), but an agent in pi is an agent
    if os.environ.get("COMPOSE_ROLE") or os.environ.get("PI_CODING_AGENT") or fc_config.session_harness() is not None:
        raise ValueError("This is the person's to decide: in the Compose app, or in a terminal of their own.")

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
    _persons_own()
    if level not in fc_config.ACCESS_LEVELS:
        raise ValueError(f'access is "full" or "checked", not {level!r}.')
    fc_config.write_config({**_config(), "access": level})

def trust(folder):
    _persons_own()
    asked, main = _resolve(folder)
    if problem := _problem(asked, main):
        raise ValueError(problem)
    with _locked():
        records = _records()  # before Claude Code's file is written: an unreadable record must not leave a trust nobody can take back
        wrote = records.get(str(main), {}).get("wrote", False)
        added = _claude_file(main) and not fc_claude.claude_trusted(main)
        if added and not fc_claude.keep_trust(main):
            raise ValueError(f"Claude Code's settings were busy, so {main} was not trusted. Try again.")
        records[str(main)] = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "wrote": wrote or added}
        try:
            _save(records)
        except OSError as e:
            if added and not fc_claude.keep_trust(main, yes=False):  # a trust with no record could never be taken back
                raise ValueError(f"compose could not record {main} ({e}) or take the trust back, so it is still trusted in {Path.home() / '.claude.json'}.")
            raise

def untrust(folder):
    _persons_own()
    asked, main = _resolve(folder)
    with _locked():
        records = _records()
        # the path as given first: a recorded folder may since be gone, renamed in case, or part of another repo
        given = str(Path(folder).expanduser().absolute())  # not abspath: it drops `link/..` without following the link
        key = next((k for k in (given, str(asked), str(main)) if k in records), None)
        if key is None:
            raise ValueError(f"compose has no record of trusting {main}.")
        if records[key]["wrote"] and _claude_file(key) and not fc_claude.keep_trust(key, yes=False):
            raise ValueError(f"Claude Code's settings were busy, so {key} is still trusted. Try again.")
        del records[key]
        _save(records)
    return key

def show(folder=None):
    chosen = fc_config.access_level(_config())
    records = _records()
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
            print(json.dumps(show(a.folder)))
        elif a.action == "set":
            set_level(a.value)
            print(f"access is {a.value}")
        elif a.action == "trust":
            trust(a.value)
            print(f"trusted: {_resolve(a.value)[1]}")
        else:
            print(f"no longer trusted by compose: {untrust(a.value)}")
    except (ValueError, OSError) as e:
        sys.exit(str(e))
