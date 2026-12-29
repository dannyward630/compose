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
    return {tuple(_words(l)) for l in fc_plan.linear_markdown(text).split("\n")} - {()}

# what is in a line beside words: a tag, as Linear's server for agents may show a reference, or a reference as it is written: a link, an address, a mention, a ticket's identifier
TAG = r"<([A-Za-z][\w-]*)\b([^<>]*)(?:/>|>(.*?)</\1>)"
PARTS = re.compile(TAG + r"|\[(?:\\.|[^\]])*\]\([^)]*\)|https?://\S*[^\s.,;:!?)]|@[\w.-]+|\b[A-Za-z][A-Za-z0-9]*-\d+\b")
TICKET = re.compile(r"(?:https?://linear\.app/[^/\s]+/issue/)?([A-Za-z][A-Za-z0-9]*-\d+)(?![\w-])", re.I)

def _words(text):
    return re.findall(r"[^\W_]+", text.lower())

def _names(tag, reference):
    """Whether a tag says that it stands for this reference: it names the same ticket and no other, or has the same address or handle."""
    said = [v.strip() for v in (*(a or b for a, b in re.findall(r"""=\s*(?:"([^"]*)"|'([^']*)')""", tag[2])), tag[3] or "")]
    ours = reference.rstrip(".,;:!?)")
    if ticket := _ticket(ours):
        return {m[1].upper() for v in said if (m := TICKET.match(v))} == {ticket}
    return any(v.lower().lstrip("@") == ours.lower().lstrip("@") if ours[0] == "@" else v == ours for v in said)

def _ticket(reference):
    """The ticket that an identifier or an address names, None for anything else: Linear makes a link of the first, and writes the second its own way."""
    m = TICKET.match(reference)
    return m[1].upper() if m and "#" not in reference else None

def _same_line(ours, shown, text=_words):
    """Whether `shown` is our line with tags, or links to the same tickets, in the place of references, everything else as it was written, as far as `text` tells."""
    a, b = list(PARTS.finditer(ours)), list(PARTS.finditer(shown))
    around = lambda line, parts: [text(line[i:j]) for i, j in zip([0, *(m.end() for m in parts)], [*(m.start() for m in parts), len(line)])]
    return len(a) == len(b) and around(ours, a) == around(shown, b) and all(x[0] == y[0] or _ticket(x[0]) and _ticket(x[0]) == _ticket(y[0]) or y[1] and not x[1] and _names(y, x[0]) for x, y in zip(a, b))

def same(ours, shown):
    """With a browser sign-in: whether the text Linear shows is ours, line for line and to the letter, but for the forms Linear gives to references."""
    a, b = ([l for l in fc_plan.linear_markdown(text or "").split("\n") if l.strip()] for text in (ours, shown))
    return len(a) == len(b) and all(x == y or _same_line(x, y, str) for x, y in zip(a, b))

def _shown_in_tags(o, new, now, missing):
    """Whether each of our lines in `missing` is in `now` as a line of its own that the text `old`, whose lines are `o`, had not, with tags for its references."""
    of = lambda text, wanted: [l for l in fc_plan.linear_markdown(text).split("\n") if _words(l) and wanted(tuple(_words(l)))]
    shown = of(now, lambda l: l not in o)
    for ours in of(new, lambda l: l in missing):
        found = next((l for l in shown if _same_line(ours, l)), None)
        if found is None:
            return False
        shown.remove(found)  # it stands for one of ours
    return True

def lost(old, new, now, signed_in=False):
    """The lines of the write `old` -> `new` that `now`, read back, does not show: a line it added that is missing, a line it took out that is back.
    With a browser sign-in (`signed_in`) a line that shows tags for its references alone is there; in doubt it is not."""
    o, n, c = lines(old), lines(new), lines(now)
    if signed_in and not (o - n) & c and _shown_in_tags(o, new, now, (n - o) - c):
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
