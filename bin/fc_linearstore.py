"""The issues of a Linear project as a signed-in workspace last read them, in one file for each project beside auth.json, shared by all compose
processes: a list of them asks Linear only for what changed since. It knows no tool: fc_linearissues gives it what asks Linear."""
import contextlib, datetime, fcntl, hashlib, json, os, re, time
import fc_auth

KEEP_SECONDS = 600  # then everything but the texts is read again, for what a change does not show by updatedAt
MARGIN = 300        # seconds before the last read from which changes are asked for again: one that came while it ran, or by a clock that is off
BATCH = 10          # the issues whose texts are read at once
LOCK_SECONDS = 5    # how long one that saves waits for another
LOG_BYTES = 256 * 1024  # a longer log of writes is begun anew
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)

def when(text):
    """The seconds since 1970 of a full time with its zone. ValueError for anything else."""
    at = datetime.datetime.fromisoformat(re.sub("Z$", "+00:00", text) if isinstance(text, str) else "")
    if at.tzinfo is None:
        raise ValueError(text)
    return at.timestamp()

def _folder(path):
    return path.parent / "linear-issues"

def _short(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]

def _log(path, holder):
    """The file that `forget` adds the ids of written issues to, and that no lock guards: its first line tells it from an earlier one."""
    return _folder(path) / f"{_short(holder)}.written"

@contextlib.contextmanager
def _locked(file):
    with os.fdopen(os.open(file.with_name(file.name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)) as f:
        until = time.monotonic() + LOCK_SECONDS
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise
                time.sleep(0.05)
        yield


class Store:
    """`rows`: the issues of `project` as Linear lists them now, by their UUID, each with its text and relations once `fill` was asked for them.
    `listed(by, direction, enough)` gives the rows of a list up to one that is `enough`, and `read(ids, names)` those of issues by themselves with the fields
    `names` more, None for one that is not in the project any more. The file is locked only to be written, never while Linear is asked. It belongs to one sign-in
    and to the fields of a row this compose keeps, `facts`; a renewed token starts it afresh too. With `whole`, no list of an earlier read is used."""
    def __init__(self, path, holder, project, facts, listed, read, whole=False):
        self.path, self.holder, self.facts, self.read = path, holder, facts, read
        self.file = _folder(path) / f"{_short(holder)}-{project.lower()}.json"
        self.who, self.log, kept, self.asked = self._who(), self._written(), self._kept(), time.time()
        kept = kept if kept.get("who") == self.who else {}
        old, wrote = kept.get("rows", {}), None
        if kept and self.log and kept["log"][0] == self.log[0]:  # None when what was written since cannot be said
            old = wrote = self._unwritten(old, kept["log"][1])
        known = wrote is not None and not whole and 0 <= self.asked - kept["at"] < KEEP_SECONDS
        self.at, self.rows = kept["at"] if known else self.asked, dict(old) if known else {}
        if known:
            since = kept["asked"] - MARGIN
            found = listed("updatedAt", "DESC", lambda row: row["id"] in old and old[row["id"]]["updatedAt"] == row["updatedAt"] and when(row["updatedAt"]) < since)
        else:
            found = listed("createdAt", "ASC", None)
        for row in found:
            self.rows[row["id"]] = self._more(row, old.get(row["id"]), known)
        if known:
            self._put([id for id in kept["rows"] if id not in self.rows], ())  # written, and further down the list
        self._save()

    @staticmethod
    def _more(row, other, relations):
        """`row` with the text, and if `relations` those too, that `other` holds of the same issue unchanged."""
        same = other and other["updatedAt"] == row["updatedAt"]
        return {**{name: other[name] for name in ("description", *(["relations"] if relations else [])) if same and name in other}, **row}

    def _unwritten(self, rows, since, to=None):
        """`rows` without the issues that the lines of the log from `since` on name."""
        wrote = set(self.lines[since:to])
        return {id: row for id, row in rows.items() if not {id.lower(), row["identifier"].lower()} & wrote}

    def _who(self):
        record = fc_auth.read_auth(self.path).get("oauth", {}).get(self.holder, {}).get("linear", {})
        return _short(json.dumps([record.get("access"), self.facts]))

    def _kept(self):
        try:
            kept = fc_auth.read_auth(self.file)
        except (OSError, ValueError):
            return {}
        return kept if isinstance(kept, dict) else {}

    def _written(self):
        """[the log's first line, how many lines follow], the lines themselves in `lines`; None when a write could not be noted there, so that nothing may be kept."""
        self.lines = []
        try:
            _folder(self.path).mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(_folder(self.path), 0o700)
            with os.fdopen(os.open(_log(self.path, self.holder), os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600), "r+", errors="replace") as f:
                if not (text := f.read()):
                    f.write(os.urandom(8).hex() + "\n")
                    f.flush()
                    f.seek(0)
                    text = f.read()
        except OSError:
            return None
        first, *self.lines = text.split("\n")[:-1]  # the last is empty, or a line that was cut and that its writer knows of
        return [first, len(self.lines)]

    def _put(self, ids, names):
        for at in range(0, len(ids), BATCH):
            part = ids[at:at + BATCH]
            for id, row in zip(part, self.read(part, names)):
                old = self.rows.pop(id, None)
                if row:
                    self.rows[row["id"]] = self._more(row, old, True)

    def fill(self, ids, names):
        """Read `names` of the issues `ids` that lack them. What was read is kept when the time runs out, so the next command goes on from it."""
        lack = [id for id in ids if any(name not in self.rows[id] for name in names)]
        try:
            self._put(lack, names)
        finally:
            if lack:
                self._save()

    def gone(self, ids):
        """Drop issues that Linear does not have in the project any more."""
        if ids:
            for id in ids:
                self.rows.pop(id, None)
            self._save()

    def _save(self):
        """Keep what was read, with what another process saved meanwhile of the same issues unchanged; its list when it asked later. Nothing when
        somebody else signed in. A store that cannot be written makes the next command slower, not this one wrong."""
        mine = {"who": self.who, "at": self.at, "asked": self.asked, "log": self.log, "rows": self.rows}
        with contextlib.suppress(OSError), _locked(self.file):
            theirs, log = self._kept(), self._written()
            if not self.log or not log or log[0] != self.log[0] or self._who() != self.who:
                return
            if theirs.get("who") == self.who and theirs["log"][0] == self.log[0]:
                new, other = (theirs, mine) if theirs["asked"] > self.asked else (mine, theirs)
                more = self._unwritten(other["rows"], other["log"][1], max(new["log"][1], other["log"][1]))  # what `other` had before a write that `new` knows of is old
                mine = {**new, "rows": {id: self._more(row, more.get(id), other["at"] >= new["at"]) for id, row in new["rows"].items()}}
            fc_auth.write_auth(self.file, mine)


def forget(path, holder, ids):
    """Issues compose wrote, or may have written, by id or identifier: every store of `holder` reads them again before it gives them. To be
    called after each write of an issue, its labels or its relations, also one whose answer was lost. It waits for nobody and never raises: a log
    that cannot take them is emptied or deleted, and one that cannot be opened keeps a reader from using a store."""
    log, line = _log(path, holder), "".join(f"{id}\n".lower() for id in ids).encode()
    try:
        f = os.open(log, os.O_WRONLY | os.O_APPEND)
    except OSError:  # nobody has read yet, or nobody can use a store
        return
    try:
        if os.fstat(f).st_size > LOG_BYTES or line and os.write(f, line) != len(line):
            raise OSError("no room")
    except OSError:
        try:
            os.ftruncate(f, 0)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(log)
    finally:
        os.close(f)

def drop(path, holder=None):
    """Delete the stores of `holder`, or of everybody: after a sign-out, a removed workspace, a key in a sign-in's place, or another person's
    sign-in, once auth.json says so. An OSError when a file cannot be deleted."""
    for file in _folder(path).glob(f"{_short(holder) if holder else ''}*.json"):
        with contextlib.suppress(BlockingIOError), _locked(file):  # who saves now is done before, and who saves later sees who is signed in
            file.unlink(missing_ok=True)
        file.unlink(missing_ok=True)
    for file in _folder(path).glob(f"{_short(holder) if holder else ''}*"):
        file.unlink(missing_ok=True)
