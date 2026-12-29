"""The record of how agents may work on this Mac: one file, kept out of ~/.compose, which the agents it governs have to write in.
Only `compose access` writes it (fc_access)."""
from __future__ import annotations  # the X | None annotations on /usr/bin/python3 3.9
import json, os, pwd, sys
from pathlib import Path

LEVELS = ("full", "checked")  # with full access, or with a safety check


def account_home():
    """The home folder the account has whatever $HOME says, which an agent can plant; None for a user with no account entry."""
    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return None

def access_file(home=None) -> Path:
    """It hangs on the home folder alone, never on COMPOSE_CONFIG: it is this Mac's, not a configuration's."""
    home = home or Path.home()
    return (home / "Library" / "Application Support" / "Compose" if sys.platform == "darwin" else home / ".local" / "share" / "compose") / "access.json"

def read():
    """{"level": one of LEVELS or None, "folders": {folder: {"at": ..., "wrote": ..., "files": [...]}}}; `wrote` says compose wrote Claude Code's entry,
    so only then is it taken back, in each of `files` (an older record names none: it is in ~/.claude.json). A damaged record raises ValueError: it is never read as no choice."""
    path = access_file()
    try:
        record = json.loads(path.read_text())
        if (record["level"] is None or record["level"] in LEVELS) and all(isinstance(r, dict) and {"at", "wrote"} <= r.keys() and isinstance(r.get("files", []), list) and all(isinstance(f, str) for f in r.get("files", [])) for r in record["folders"].values()):
            return record
    except FileNotFoundError:
        return {"level": None, "folders": {}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    raise ValueError(f"{path} is not what compose wrote there: fix it or delete it.")

def level():
    """The level that counts: `full` only from the account's own home, since a planted HOME leads to a planted record."""
    picked, account = read()["level"], account_home()
    return None if picked == "full" and not (account and _same(Path.home(), account)) else picked

def _same(a, b):
    """samefile, since this Mac's paths ignore case."""
    return a == b or (os.path.exists(a) and os.path.exists(b) and os.path.samefile(a, b))

def opens(folder):
    """Whether an agent that may write `folder` could write the record, this home's or the account's: it is, holds or lies in the record's
    folder. That folder counts with its links followed and as spelled: whoever can write where a link lies can point it elsewhere."""
    folder = Path(folder).resolve()
    spelled = {access_file(home).parent for home in (Path.home(), account_home()) if home}
    return any(any(_same(folder, p) for p in (held, *held.parents)) or any(_same(p, held) for p in folder.parents)
               for held in spelled | {h.resolve() for h in spelled})
