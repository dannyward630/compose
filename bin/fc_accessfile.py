"""The record of how agents may work on this Mac: one file, kept out of ~/.compose, which the agents it governs have to write in.
Only `compose access` writes it (fc_access)."""
from __future__ import annotations  # the X | None annotations on /usr/bin/python3 3.9
import json, os, sys
from pathlib import Path

LEVELS = ("full", "checked")  # with full access, or with a safety check


def access_file() -> Path:
    """It hangs on the home folder alone, never on COMPOSE_CONFIG: it is this Mac's, not a configuration's."""
    home = Path.home()
    return (home / "Library" / "Application Support" / "Compose" if sys.platform == "darwin" else home / ".local" / "share" / "compose") / "access.json"

def read():
    """{"level": one of LEVELS or None, "folders": {folder: {"at": ..., "wrote": ...}}}; `wrote` says compose wrote Claude Code's entry,
    so only then is it taken back. A damaged record raises ValueError: it is never read as no choice."""
    path = access_file()
    try:
        record = json.loads(path.read_text())
        if (record["level"] is None or record["level"] in LEVELS) and all(isinstance(r, dict) and {"at", "wrote"} <= r.keys() for r in record["folders"].values()):
            return record
    except FileNotFoundError:
        return {"level": None, "folders": {}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    raise ValueError(f"{path} is not what compose wrote there: fix it or delete it.")

def opens(folder):
    """Whether an agent that may write `folder` could write the record: it is, holds or lies in the record's folder. samefile, since
    this Mac's paths ignore case."""
    folder, held = Path(folder).resolve(), access_file().parent.resolve()
    same = lambda a, b: a == b or (os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b))
    return any(same(folder, p) for p in (held, *held.parents)) or any(same(p, held) for p in folder.parents)
