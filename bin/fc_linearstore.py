"""The issues of a Linear project as a signed-in workspace last read them, in one file for each project beside auth.json, shared by all compose
processes: a list of them asks Linear only for what changed since. It knows no tool: fc_linearagent gives it what asks Linear."""
import hashlib, json, os, re, time
import fc_auth

KEEP_SECONDS = 600  # then everything is read again, for what a change does not show by updatedAt
MARGIN = 300        # seconds before the last read from which changes are asked for again: one that came while it ran, or by a clock that is off
BATCH = 10          # the issues whose texts are read, and kept, at once
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)

def _folder(path):
    return path.parent / "linear-issues"

def _short(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class Store:
    """`rows`: the issues of `project` as Linear lists them now, by their UUID, each with its text once `texts` was asked for it. `listed(by,
    direction, enough)` gives the rows of a list up to one that is `enough`, and `read(ids, text)` those of issues by themselves, None for one that is not in the
    project any more. The file is locked only to be written, never while Linear is asked. It belongs to one sign-in and to the fields of a
    row this compose keeps, `facts`; a renewed token starts it afresh too."""
    def __init__(self, path, holder, project, facts, listed, read):
        self.path, self.holder, self.facts, self.read = path, holder, facts, read
        self.file = _folder(path) / f"{_short(holder)}-{project.lower()}.json"
        self.who = self._who()
        kept, self.asked = self._kept(), time.time()
        if kept.get("who") != self.who or not 0 <= self.asked - kept["at"] < KEEP_SECONDS or "rows" not in kept:
            kept = {"who": self.who, "at": self.asked, "turn": os.urandom(8).hex(), "forgotten": {}}
            self._write(lambda now: kept)  # there from now on, so that `forget` can say what this read may have had too early
        self.at, self.turn, self.forgotten = kept["at"], kept["turn"], kept["forgotten"]
        self.rows = {id: row for id, row in kept.get("rows", {}).items() if id not in self.forgotten}
        if "rows" in kept:
            since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(kept["asked"] - MARGIN))
            found = listed("updatedAt", "DESC", lambda row: row["id"] in self.rows and self.rows[row["id"]]["updatedAt"] == row["updatedAt"] < since)
        else:
            found = listed("createdAt", "ASC", None)
        for row in found:
            old = self.rows.get(row["id"], {})
            self.rows[row["id"]] = {**({"description": old["description"]} if "description" in old and old["updatedAt"] == row["updatedAt"] else {}), **row}
        self._put([id for id in self.forgotten if id not in {row["id"] for row in found}], False)
        self._save()

    def _who(self):
        record = fc_auth.read_auth(self.path).get("oauth", {}).get(self.holder, {}).get("linear", {})
        return _short(json.dumps([record.get("access"), self.facts]))

    def _kept(self):
        try:
            return fc_auth.read_auth(self.file)
        except (OSError, ValueError):
            return {}

    def _put(self, ids, text):
        for id, row in zip(ids, self.read(ids, text)):
            self.rows.pop(id, None)
            if row:
                self.rows[row["id"]] = row

    def texts(self, ids):
        """Read the texts of the issues `ids` that are not here yet. What was read is kept when the time runs out, so the next command goes on from it."""
        lack = [id for id in ids if "description" not in self.rows[id]]
        try:
            for at in range(0, len(lack), BATCH):
                self._put(lack[at:at + BATCH], True)
        finally:
            if lack:
                self._save()

    def _save(self):
        """Keep what was read, unless another process did meanwhile or somebody else signed in: this command has its answer all the same."""
        def new(now):
            if now.get("turn") != self.turn or self._who() != self.who:
                return now
            self.turn = os.urandom(8).hex()
            return {"who": self.who, "at": self.at, "asked": self.asked, "turn": self.turn, "rows": self.rows,
                    "forgotten": {id: when for id, when in now["forgotten"].items() if self.forgotten.get(id) != when}}  # forgotten after this read began
        self._write(new)

    def _write(self, new):
        try:
            with fc_auth.change(self.file) as now:
                kept = new(dict(now))
                now.clear()
                now.update(kept)
        except ValueError:  # not JSON any more
            self.file.unlink(missing_ok=True)
        except OSError:
            pass  # a store that cannot be written makes the next command slower, not this one wrong


def forget(path, holder, ids):
    """Issues compose wrote, or may have written, by id or identifier: every store of `holder` reads them again before it gives them.
    To be called after each write of an issue, its labels or its relations, also one whose answer was lost."""
    for file in _folder(path).glob(f"{_short(holder)}-*.json"):
        try:
            with fc_auth.change(file) as kept:
                rows = kept["rows"].values() if "rows" in kept else None  # None while it is read for the first time
                wrote = ids if rows is None else [row["id"] for row in rows if {row["id"], row["identifier"].lower()} & {id.lower() for id in ids}]
                kept["forgotten"].update({id: os.urandom(8).hex() for id in wrote})  # an issue that is new here shows by its updatedAt
        except (ValueError, KeyError):
            file.unlink(missing_ok=True)
