import json, os, time
from pathlib import Path


def _dir():
    return Path.home() / ".compose" / "started"


def record(pid, kind, project, waiter=None, until=None, cwd=None, pane=None):
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{pid}.json.tmp"
    tmp.write_text(json.dumps({"pid": pid, "kind": kind, "project": project, "waiter": waiter, "until": until, "cwd": cwd, **({"pane": pane} if pane else {}), "at": time.time()}))
    os.replace(tmp, d / f"{pid}.json")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def real_pid(n):
    """Whether `n` can be the pid of one process of the user's: to kill(2), -1 is every process, 0 the caller's group, and 1 is launchd."""
    return type(n) is int and 1 < n < 2 ** 31


text = lambda v: type(v) is str
FIELDS = {"kind": text, "project": text, "waiter": real_pid, "until": lambda v: type(v) in (int, float), "cwd": text}


def entries():
    """Every record with a real pid and a time, oldest first. A field that is missing or of another kind reads as None, which every reader takes as
    not known: skipping the record would make the process a stranger's to the shed, never paused, freed or forgotten."""
    out = []
    for f in _dir().glob("*.json"):
        try:
            e = json.loads(f.read_text())
            if not real_pid(e["pid"]):
                continue
            e["alive"], e["at"] = _alive(e["pid"]), float(e["at"])  # `at` here, so a record the sort below cannot place is skipped too
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            continue
        out.append({**e, **{k: e[k] if ok(e.get(k)) else None for k, ok in FIELDS.items()}})
    return sorted(out, key=lambda e: e["at"])


def forget(pid):
    try:
        (_dir() / f"{pid}.json").unlink()
    except OSError:
        pass
