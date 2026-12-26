import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

KEYS = {"input_tokens": "input", "cache_creation_input_tokens": "cache_created",
        "cache_read_input_tokens": "cache_read", "output_tokens": "output"}


def log_dir(cwd):
    slug = "".join(c if c.isascii() and c.isalnum() else "-" for c in str(cwd))
    return Path.home() / ".claude" / "projects" / slug


_cache = {}  # path -> what was read so far: the offset after the last complete line, the ids seen, the running sums


def _when(entry):
    return datetime.strptime(entry["timestamp"], "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def usage(path):
    """Turns, tokens, and model of a session log. A log is append-only and a live one grows every turn to tens of MB, so
    only the bytes added since the last read are parsed; a log rewritten shorter is read from the start; a line still being
    written (no newline yet) waits for the next read. The read is also kept on disk, so a new process returns an unchanged
    log's result without opening it and continues a grown one from the saved offset."""
    p = Path(path).resolve()
    return _read(p, os.stat(p))["result"]


def usage_on(path, day):
    """The tokens of the messages of one local day, "YYYY-MM-DD"; a log not written since that day began is not opened."""
    p = Path(path).resolve()
    st = os.stat(p)
    if st.st_mtime >= time.mktime(time.strptime(day, "%Y-%m-%d")):
        sums = _read(p, st, by_day=True)["days"].get(day)
        if sums:
            return dict(sums)
    return dict.fromkeys(KEYS.values(), 0)


def _read(p, st, by_day=False):
    """What has been read of the log, up to date. A cache from before `days` serves only an unchanged log when no day is
    asked for: continued from its offset, its days would hold the new lines alone."""
    saved = Path.home() / ".compose" / "usage" / (hashlib.sha1(str(p).encode()).hexdigest() + ".json")
    c = _cache.get(str(p))
    if not c:
        try:
            kept = json.loads(saved.read_text())
            c = {k: kept[k] for k in ("offset", "seen", "model", "turns", "sums", "result", "stat")}
            if "days" in kept:
                c["days"] = kept["days"]
            c["seen"] = set(c["seen"])
            c["stat"] = tuple(c["stat"])
        except (OSError, ValueError, KeyError, TypeError):  # missing, torn, short or the wrong shape: read the log afresh
            c = None
    if c and "days" not in c and (by_day or c["stat"] != (st.st_mtime, st.st_size)):
        c = None
    if c and c["stat"] == (st.st_mtime, st.st_size):
        _cache[str(p)] = c
        return c
    if not c or st.st_size < c["offset"]:
        c = {"offset": 0, "seen": set(), "model": None, "turns": 0, "sums": dict.fromkeys(KEYS.values(), 0), "days": {}}
    with open(p, "rb") as f:
        f.seek(c["offset"])
        for line in f:
            if not line.endswith(b"\n"):
                break
            c["offset"] += len(line)
            try:
                obj = json.loads(line)
            except ValueError:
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
            try:  # shortcut: the day is the zone's at the time of reading; keep UTC hours if past days must move with the Mac
                day = c["days"].setdefault(_when(obj).astimezone().strftime("%Y-%m-%d"), dict.fromkeys(KEYS.values(), 0))
            except (KeyError, TypeError, ValueError):  # no readable time: in the totals, on no day
                day = None
            for src, dst in KEYS.items():
                n = msg.get("usage", {}).get(src) or 0
                c["sums"][dst] += n
                if day is not None:
                    day[dst] += n
    c["result"] = dict(model=c["model"], turns=c["turns"], **c["sums"])
    c["stat"] = (st.st_mtime, st.st_size)
    _cache[str(p)] = c
    tmp = saved.with_name(f"{saved.name}.{os.getpid()}.{threading.get_ident()}.tmp")  # a name of its own: two processes saving at once never meet
    try:
        saved.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({"offset": c["offset"], "seen": sorted(c["seen"], key=lambda i: (i is None, i or "")), "model": c["model"],
                                   "turns": c["turns"], "sums": c["sums"], "result": c["result"], "stat": c["stat"], "days": c["days"]}))
        os.replace(tmp, saved)
    except OSError:  # the cache is only a shortcut: a save that fails costs the next process one full read
        pass
    return c


_firsts = {}  # path -> the log's first user line, which never changes; a log with none yet is read again


def _first_user(path):
    if str(path) in _firsts:
        return _firsts[str(path)]
    try:
        with open(path) as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("type") == "user":
                    _firsts[str(path)] = obj
                    return obj
    except OSError:
        pass
    return None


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
    if hit and hit[0] == stamp and hit[1].exists():
        return hit[1]
    best = _find_session(d, started_at, str(brief_file))
    if best:  # never a miss: a log's first turn can be written after the directory last changed
        _found[key] = (stamp, best)
    return best


def _find_session(d, started_at, brief):
    best = _newest_since(d, time.mktime(time.strptime(started_at, "%Y-%m-%d %H:%M:%S")), brief)
    if best is None and os.path.exists(brief):  # started_at is local time, so a change of zone moves it; the brief's mtime does not
        best = _newest_since(d, os.path.getmtime(brief), brief)
    return best


def _newest_since(d, start, brief):
    best = None
    for f in d.glob("*.jsonl"):
        line = _first_user(f)
        if line is None:
            continue
        if _when(line).timestamp() < start - 120:
            continue
        content = line.get("message", {}).get("content")
        if isinstance(content, list):
            content = " ".join(b.get("text", "") for b in content if isinstance(b, dict))
        if isinstance(content, str) and brief in content:
            mt = f.stat().st_mtime
            if best is None or mt > best[0]:
                best = (mt, f)
    return best[1] if best else None
