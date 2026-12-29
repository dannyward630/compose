import contextlib
import hashlib
import json
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

KEYS = {"input_tokens": "input", "cache_creation_input_tokens": "cache_created",
        "cache_read_input_tokens": "cache_read", "output_tokens": "output"}


def log_dir(cwd):
    slug = "".join(c if c.isascii() and c.isalnum() else "-" for c in str(cwd))
    return Path.home() / ".claude" / "projects" / slug


_cache = {}  # path -> what was read so far: the offset after the last complete line, the ids seen, the running sums


def _when(stamp):
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def usage(path):
    """Turns, tokens, and model of a session log. A log is append-only and a live one grows every turn to tens of MB, so
    only the bytes added since the last read are parsed; a log rewritten shorter is read from the start; a line still being
    written (no newline yet) waits for the next read. The read is also kept on disk, so a new process returns an unchanged
    log's result without opening it and continues a grown one from the saved offset."""
    p = Path(path).resolve()
    return _read(p, os.stat(p))["result"]


def usage_on(path, day):
    """The tokens of the messages of one local day, "YYYY-MM-DD"; a log not written since that day began is not opened."""
    out = dict.fromkeys(KEYS.values(), 0)
    for sums in by_model(path, day).values():
        for k in out:
            out[k] += sums[k]
    return out


def by_model(path, day):
    """`usage_on` split by model: {model: tokens}."""
    p = Path(path).resolve()
    st = os.stat(p)
    first = date.fromisoformat(day)
    start, end = (time.mktime(d.timetuple()) for d in (first, first + timedelta(1)))  # midnight to midnight in the zone of now
    out = {}
    if st.st_mtime >= start:
        for quarter, models in _read(p, st, by_day=True)["by_quarter"].items():
            if start <= int(quarter) * 900 < end:
                for model, sums in models.items():
                    total = out.setdefault(model, dict.fromkeys(KEYS.values(), 0))
                    for k in total:
                        total[k] += sums[k]
    return out


def with_subagents(path):
    """The log, then the logs of the subagents it started (a workflow's lie deeper)."""
    path = Path(path)
    found = os.walk(path.with_suffix("") / "subagents")
    return [path, *sorted(Path(d) / f for d, _, files in found for f in files if f.startswith("agent-") and f.endswith(".jsonl"))]


def _saved_name(p):
    return hashlib.sha1(os.fsencode(str(p))).hexdigest() + ".json"


def _prune(d):
    """Once a day, drop from the cache folder `d` the files of logs that are gone (Claude Code deletes its old ones) and what a save cut
    short left. Not by age: a file is as old as its log's last line, and an old log still there would be read whole again.
    A log reached through a link out of ~/.claude/projects is not seen here: its file goes too, and costs one full read a day."""
    mark, day_ago = d / "pruned", time.time() - 86400
    if mark.exists() and mark.stat().st_mtime > day_ago:
        return
    mark.touch()  # first, so another process does not do it too; both doing it is harmless
    files = list(d.iterdir())  # before the logs: a log begun since keeps its file
    errors = []
    found = os.walk((Path.home() / ".claude" / "projects").resolve(), onerror=errors.append)
    logs = {_saved_name(os.path.join(at, f)) for at, _, names in found for f in names if f.endswith(".jsonl")}
    for f in files if logs and not errors else []:  # a folder that is away or unreadable says nothing of its logs
        with contextlib.suppress(FileNotFoundError):
            if f.suffix == ".json" and f.name not in logs or f.suffix == ".tmp" and f.stat().st_mtime < day_ago:
                f.unlink()


def _read(p, st, by_day=False):
    """What has been read of the log, up to date. `by_quarter` sums tokens by UTC quarter hour (epoch seconds // 900) and
    model, so a day can be added up in any zone. A cache without it serves only an unchanged log when no day is asked for: continued from its
    offset, it would hold the new lines alone."""
    saved = Path.home() / ".compose" / "usage" / _saved_name(p)
    c = _cache.get(str(p))
    if not c:
        try:
            kept = json.loads(saved.read_text())
            c = {k: kept[k] for k in ("offset", "seen", "model", "turns", "sums", "result", "stat")}
            if "by_quarter" in kept:
                c["by_quarter"] = kept["by_quarter"]
            c["seen"] = set(c["seen"])
            c["stat"] = tuple(c["stat"])
        except (OSError, ValueError, KeyError, TypeError):  # missing, torn, short or the wrong shape: read the log afresh
            c = None
    if c and "by_quarter" not in c and (by_day or c["stat"] != (st.st_mtime, st.st_size)):
        c = None
    if c and c["stat"] == (st.st_mtime, st.st_size):
        _cache[str(p)] = c
        return c
    if not c or st.st_size < c["offset"]:
        c = {"offset": 0, "seen": set(), "model": None, "turns": 0, "sums": dict.fromkeys(KEYS.values(), 0), "by_quarter": {}}
    with open(p, "rb") as f:
        f.seek(c["offset"])
        for line in f:
            if not line.endswith(b"\n"):
                break
            c["offset"] += len(line)
            if b'"assistant"' not in line:  # parsing is what a first read costs
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            msg = obj.get("message")
            if obj.get("type") != "assistant" or not isinstance(msg, dict):
                continue
            mid = msg.get("id")
            if mid in c["seen"]:
                continue
            c["seen"].add(mid)
            c["turns"] += 1
            if c["model"] is None:
                c["model"] = msg.get("model")
            try:
                models = c["by_quarter"].setdefault(str(int(_when(obj["timestamp"]).timestamp()) // 900), {})
                quarter = models.setdefault(str(msg.get("model")), dict.fromkeys(KEYS.values(), 0))
            except (KeyError, TypeError, ValueError):  # no readable time: in the totals, on no day
                quarter = None
            for src, dst in KEYS.items():
                n = msg.get("usage", {}).get(src) or 0
                c["sums"][dst] += n
                if quarter is not None:
                    quarter[dst] += n
    c["result"] = dict(model=c["model"], turns=c["turns"], **c["sums"])
    c["stat"] = (st.st_mtime, st.st_size)
    _cache[str(p)] = c
    tmp = saved.with_name(f"{saved.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # a name of its own: two processes saving at once never meet
    try:
        saved.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"offset": c["offset"], "seen": sorted(c["seen"], key=lambda i: (i is None, i or "")), "model": c["model"],
                                   "turns": c["turns"], "sums": c["sums"], "result": c["result"], "stat": c["stat"], "by_quarter": c["by_quarter"]}))
        os.replace(tmp, saved)
        _prune(saved.parent)
    except OSError:  # the cache is only a shortcut: a save that fails costs the next process one full read
        pass
    return c


_firsts = {}  # path -> (timestamp, text) of the log's first user line, which never changes; a log with none yet is read again


def _first_user(path):
    if str(path) in _firsts:
        return _firsts[str(path)]
    try:
        with open(path, errors="replace") as f:  # a bad byte costs its line, not the log
            for line in f:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("type") == "user":
                    msg = obj.get("message")
                    content = msg.get("content") if isinstance(msg, dict) else None
                    if isinstance(content, list):  # its text alone: a pasted image is not kept for the life of the process
                        content = " ".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
                    first = _firsts[str(path)] = (obj.get("timestamp"), content if isinstance(content, str) else "")
                    return first
    except OSError:
        pass
    return None


def _briefed(d, brief):
    """(log, stamp of its first user line) of every log in `d` whose first user line names `brief`."""
    for f in d.glob("*.jsonl"):
        line = _first_user(f)
        if line and brief in line[1]:
            yield f, line[0]


_found = {}


def find_session(cwd, started_at, brief_file):
    """The session log of the teammate started at started_at with brief_file, or None. The directory is read again only when
    a log was added since (its mtime): a parked `watch` and the status board ask for every teammate every two seconds."""
    d = log_dir(cwd)
    if not d.is_dir():
        return None
    key = (str(d), started_at, str(brief_file))
    stamp = os.stat(d).st_mtime_ns
    hit = _found.get(key)
    if hit and hit[0] == stamp and (hit[1] is None or hit[1].exists()):
        return hit[1]
    best = _find_session(d, started_at, str(brief_file))
    _found[key] = (stamp, best)
    return best


def sessions_of(cwd, brief_file, since=0):
    """Every session log of the teammate with brief_file that began at `since` (epoch) or later, those from before a restart included.
    Kept as find_session keeps its answer."""
    d = log_dir(cwd)
    if not d.is_dir():
        return []
    key, stamp = (str(d), str(brief_file)), os.stat(d).st_mtime_ns
    hit = _found.get(key)
    if not hit or hit[0] != stamp:
        hit = _found[key] = (stamp, list(_briefed(d, key[1])))
    return [f for f, stamp in hit[1] if not since or _when(stamp).timestamp() >= since]


def _find_session(d, started_at, brief):
    best = _newest_since(d, time.mktime(time.strptime(started_at, "%Y-%m-%d %H:%M:%S")), brief)
    if best is None and os.path.exists(brief):  # started_at is local time, so a change of zone moves it; the brief's mtime does not
        best = _newest_since(d, os.path.getmtime(brief), brief)
    return best


def _newest_since(d, start, brief):
    best = None
    for f, stamp in _briefed(d, brief):
        if _when(stamp).timestamp() < start - 120:
            continue
        try:
            mt = f.stat().st_mtime
        except OSError:  # deleted since it was listed; its remembered first line skipped the open that would have said so
            continue
        if best is None or mt > best[0]:
            best = (mt, f)
    return best[1] if best else None
