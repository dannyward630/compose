"""A Linear issue's description is read, changed and written back whole, so two writers at once lose one change (#550). `issue_lock` makes
compose commands on one machine take turns per issue, and `lost` says which lines of a write are not on the issue when it is read back."""
import fcntl, hashlib, re, time
from contextlib import contextmanager
from pathlib import Path
import fc_plan

class LostWrite(RuntimeError):
    """A write Linear served back without this command's change: another writer's whole description replaced it."""

@contextmanager
def issue_lock(ident):
    """Held from a command's read of an issue until Linear serves its write, so another compose command on this machine reads after it.
    shortcut: keyed by the id as given, so `ENG-7` and its uuid are two locks; callers pass the identifier. A person editing in Linear is not covered."""
    key = hashlib.sha1(str(ident).strip().lower().encode()).hexdigest()[:12]
    path = Path.home() / ".compose" / "locks" / f"linear-{key}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # released when `f` closes, also when the process ends
        yield

def lines(text):
    """The words of each line Linear keeps of `text`, so a line it punctuates its own way still reads the same."""
    return {tuple(re.findall(r"[^\W_]+", l.lower())) for l in fc_plan.linear_markdown(text).split("\n")} - {()}

# what Linear's server for agents may show as a tag, or as another tag than was written: a link, an address, a mention, a ticket's identifier
REFERENCE = re.compile(r"<([\w-]+)\b[^<>]*>.*?</\1>|<[^<>]*>|\[(?:\\.|[^\]])*\]\([^)]*\)|https?://\S+|@[\w.-]+|\b[A-Za-z][A-Za-z0-9]*-\d+\b")

def _only_references_differ(o, new, now, missing):
    """Whether each of the lines `missing` is in `now` with its references shown another way, as a line that the text `old`, whose lines are `o`, had not."""
    words = lambda l: re.findall(r"[^\W_]+", l.lower())
    def bare(text, of):  # [(the words around the references, the tickets it names)]
        return [(words(REFERENCE.sub(" ", l)), set(re.findall(r"\b[A-Z][A-Z0-9]*-\d+\b", re.sub(r"<[^<>]*>", " ", l))))
                for l in fc_plan.linear_markdown(text).split("\n") if of(tuple(words(l))) and REFERENCE.search(l)]
    shown, wanted = bare(now, lambda l: l not in o), bare(new, lambda l: l in missing)
    return len(wanted) >= len(missing) and all(any(around == a and (not named or not n or named & n) for a, n in shown) for around, named in wanted)

def lost(old, new, now, signed_in=False):
    """The lines of the write `old` -> `new` that `now`, read back, does not show: a line it added that is missing, a line it took out that is back.
    With a browser sign-in (`signed_in`) a line whose links and mentions alone are shown another way is there."""
    o, n, c = lines(old), lines(new), lines(now)
    if signed_in and not (o - n) & c and _only_references_differ(o, new, now, (n - o) - c):
        return []
    return sorted(" ".join(l) for l in ((n - o) - c) | ((o - n) & c))

def check(old, new, now, signed_in=False):
    """Raise LostWrite when `now`, read back after the write `old` -> `new`, lacks its change."""
    gone = lost(old, new, now, signed_in)
    if gone and signed_in:
        raise LostWrite(f"Linear took the change, and shows another text than the one written ({'; '.join(gone[:3])}): it may show a part of it in its own way, or the text was changed since. "
                        "Do not repeat the change before you looked in Linear, or it may be there twice")
    if gone:
        raise LostWrite(f"another write replaced this one, so its change is not on the issue ({'; '.join(gone[:3])}): look at the issue before repeating it (`compose linear get <id> --body --fresh`, or `compose decisions`): repeat the change only if it is not there, or it is written twice")

def settle(read, old, new, seconds, poll, signed_in=False):
    """The text `read()` serves once it shows the write `old` -> `new`, else the last it served after `seconds`. A text that is not `new` is not yet a verdict: Linear
    can serve a body from before the write, or another writer's, for a few reads. The reads back off, `poll` doubling: seven over a 30 s wait."""
    deadline = time.monotonic() + seconds
    while True:
        now = (read() or "").strip()
        if (now != old and not lost(old, new, now, signed_in)) or time.monotonic() >= deadline:
            return now
        time.sleep(min(poll, max(0, deadline - time.monotonic())))
        poll *= 2  # a read is a request out of the key's 2,500 an hour: a write slow to show costs a handful, not one every half second
