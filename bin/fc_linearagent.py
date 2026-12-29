"""Linear for a workspace that is signed in in the browser: compose's own GraphQL questions, answered with the tools of Linear's server for
agents, in the shape they ask for. This is the ONE module that knows a tool's name, its inputs and how its answer is read: after a change
by Linear, only this file and tests/linear_agent change. Nothing on a pasted key's way imports it (fc_linearapi.linear_gql does, once it
holds a sign-in).

A *thing* is a dict under GraphQL's names. A value may be a function of the field's arguments, called only when it is asked for.
ROOTS holds the resolver of each root field, FIELDS how each field of a kind is selected from a tool and read from its row."""
import threading
import fc_linearmcp, fc_lineargql

Unknown, Refused = fc_lineargql.Unknown, fc_linearmcp.Refused
PAGE = 50    # the most rows a listing tool gives at once
BATCH = 10   # the most things RetrieveEntities takes at once
CHANGED = "Linear changed how its tools work, and this compose is older than that change. Update compose, or use a key meanwhile."

ROOTS = {}     # (operation, root field) -> resolver(door, field): the thing, the whole list of a connection, or None
FIELDS = {}    # kind, as RetrieveEntities names it -> {GraphQL name: (the tool's name, True or the nested selection, read(value, row, door))}
EXPECTED = {}  # tool -> the inputs compose sends it, nested ones by dots: what the check of the tools compares


class Changed(RuntimeError):
    """A tool compose needs is not as compose knows it, by a look at the server's own list or by an answer that lacks what was selected."""
    def __init__(self):
        super().__init__(CHANGED)


class Door:
    """The tools, for one question of the workspace `holder`: nothing is sent after `deadline` (time.monotonic())."""
    def __init__(self, path, holder, deadline):
        self.path, self.holder, self.deadline = path, holder, deadline

    def read(self, tool, arguments):
        return self._call(tool, arguments, False)

    def write(self, tool, arguments):
        """As `read`, for a tool that changes something: an OSError when it may have gone through."""
        return self._call(tool, arguments, True)

    def _call(self, tool, arguments, write):
        try:
            return fc_linearmcp.call(self.path, self.holder, tool, arguments, write, self.deadline)
        except Refused as e:
            if e.suspect and altered(fc_linearmcp.tools(self.path, self.holder), [tool]):
                raise Changed from None
            raise

    def pages(self, tool, arguments, most=PAGE):
        """Every row a listing tool has, from all its pages. Each page begins with the last row of the one before: when it is another one, the
        list moved in between, so a row may have been skipped, and it is read again from the start."""
        for _ in range(3):
            out = []
            while True:
                answer = self.read(tool, {**arguments, "limit": most, "skip": max(0, len(out) - 1)})
                found, page = rows(answer), answer.get("page")
                if not isinstance(page, dict) or not isinstance(page.get("hasMore"), bool):  # to confirm with the real server
                    raise Changed
                if out and (not found or found[0].get("id") != out[-1].get("id")):
                    break
                out += found[1:] if out else found
                if not page["hasMore"]:
                    return out
                if len(found) < 2:  # more is said to follow, and none comes
                    raise Changed
        raise RuntimeError("What was asked for kept changing in Linear while it was read, so it was not read whole. Try again in a moment.")

    def entities(self, kind, ids, select):
        """The rows of `kind` for each of `ids`, in their order, None for one Linear does not have."""
        out = []
        for at in range(0, len(ids), BATCH):
            out += self._some(kind, ids[at:at + BATCH], select)
        return out

    def _some(self, kind, ids, select):
        try:
            found = rows(self.read("RetrieveEntities", {"entities": [{"type": kind, "id": i} for i in ids], "selectByType": {kind: select}}))
        except Refused as e:
            if not missing(e):
                raise
            return [None] if len(ids) == 1 else [row for i in ids for row in self._some(kind, [i], select)]
        if len(ids) == len(found) == 1:  # also one asked for by its slug, its address or a former identifier
            return found
        by = {str(row.get(k)).lower(): row for row in found for k in ("id", "identifier", "slugId", "url") if row.get(k)}
        return [by.get(str(i).lower()) for i in ids]


# ---------- reading an answer ----------
def rows(answer):
    """The one list an answer holds. To confirm with the real server: under which name each tool gives it."""
    lists = [v for k, v in answer.items() if isinstance(v, list)]
    if len(lists) != 1 or not all(isinstance(r, dict) for r in lists[0]):
        raise Changed
    return lists[0]

def items(value):
    """The things of a list inside a row, plain or in a window."""
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        return value["items"]
    if not isinstance(value, list):
        raise Changed
    return value

def missing(refused):
    """Whether a refusal says that a thing is not there. To confirm with the real server."""
    return "not found" in refused.text.lower() or "does not exist" in refused.text.lower()

def select(kind, tree):
    """What a tool is asked to give of `kind` for the fields in `tree`, its id always."""
    out = {"id": True}
    for f in tree:
        if f.name not in FIELDS[kind]:
            raise Unknown(f.name)
        name, how, _ = FIELDS[kind][f.name]
        if name:
            out[name] = how(f) if callable(how) else how
    return out

def thing(kind, row, door):
    """The row of a tool as a thing of `kind`: each field is read when it is asked for, and one that was selected and is not there is Changed."""
    def value(name, how, read):
        def get(arguments):
            if name and name not in row:
                raise Changed
            return read(row.get(name), row, door)
        return get
    return row and {field: value(*spec) for field, spec in FIELDS[kind].items()}

def plain(value, row, door):
    return value

def altered(listed, needed=None):
    """The tools of EXPECTED, or of `needed`, that the server's list no longer has as compose uses them. Task 6 fills this in."""
    names = {t.get("name") for t in listed}
    return [t for t in (needed or EXPECTED) if t not in names]


# ---------- what was given out, and is about to be changed ----------
TEXTS = {"Issue": ("description", "ticket"), "Document": ("content", "document"), "Project": ("content", "project")}  # kind -> (the text of it, what a person calls it)
_given = threading.local()  # each thread edits what it read itself: another's later read must not vouch for its edit

def _memory():
    return _given.__dict__.setdefault("out", {})

def gave(kind, id, text):
    """Remember that `text` is what the thing with this UUID was given out with, as the tool gave it: whoever reads one of TEXTS calls this."""
    _memory()[kind, id.lower()] = text or ""

def found(door, kind, id, select):
    """The row of the one thing `id` names, with everything selected in it."""
    row = door.entities(kind, [id], {"id": True, **select})[0]
    if not row:
        raise RuntimeError(f"Entity not found: {kind}")
    if any(name not in row for name in ("id", *select)):
        raise Changed
    return row

def check(door, kind, id):
    """Right before the text of a thing is replaced: read it again and refuse when it is not the one last given out, for then the edit was not
    made from it. Gives the thing's UUID. The next edit has to read again, since Linear may keep a text otherwise than it was written."""
    name, word = TEXTS[kind]
    row = found(door, kind, id, {name: True})
    if not isinstance(row[name], (str, type(None))):
        raise Changed
    at = kind, row["id"].lower()
    if at not in _memory():
        raise RuntimeError(f"Read the {word} first: this command has not seen its text, so nothing was written.")
    if _memory()[at] != (row[name] or ""):
        raise RuntimeError(f"The {word} changed meanwhile, so nothing was written. Read it again and repeat the edit.")
    del _memory()[at]
    return row["id"]

def _labels_given(part):
    """Remember the labels each ticket in an answer was given out with: its list may have been cut, and a write of the whole list must spare the rest."""
    if isinstance(part, dict) and part.get("id") and isinstance(part.get("labels"), dict):
        labels = part["labels"].get("nodes") or []
        if all("id" in label for label in labels):
            _memory()["labels", part["id"].lower()] = [label["id"] for label in labels]
    for inner in part.values() if isinstance(part, dict) else part if isinstance(part, list) else ():
        _labels_given(inner)


# ---------- a question ----------
def _field(of, name, arguments):
    if name not in of:
        raise Unknown(name)
    value = of[name]
    return value(arguments) if callable(value) else value

def answer(path, holder, query, variables, deadline):
    """What Linear's ordinary API would answer under `data`, for the workspace that holds the sign-in."""
    question, door = fc_lineargql.parse(query, variables), Door(path, holder, deadline)
    root = question.field
    if (question.operation, root.name) not in ROOTS:
        raise Unknown(root.name)
    out = fc_lineargql.shaped((root,), None, lambda of, name, arguments: ROOTS[question.operation, name](door, root) if of is None else _field(of, name, arguments))
    _labels_given(out)
    return out

def root(name, operation="query"):
    def known(resolver):
        ROOTS[operation, name] = resolver
        return resolver
    return known


# ---------- group: teams, people, labels, files, the viewer ----------
EXPECTED["GetCurrentUser"] = ["select"]

@root("viewer")
def _viewer(door, field):
    me = door.read("GetCurrentUser", {"select": {"id": True, "name": True, "organization": True}}).get("user")
    if not isinstance(me, dict) or not isinstance(me.get("organization"), dict):
        raise Changed
    org = me["organization"]
    return {"id": me["id"], "name": me["name"], "organization": {"name": org["name"], "urlKey": org.get("slug") or org.get("urlKey")}}


# ---------- group: reading tickets ----------


# ---------- group: writing tickets and relations ----------


# ---------- group: comments, projects, milestones, documents ----------
