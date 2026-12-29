"""Linear for a workspace that is signed in in the browser: compose's own GraphQL questions, answered with the tools of Linear's server for
agents, in the shape they ask for. This is the ONE module that knows a tool's name, its inputs and how its answer is read: after a change
by Linear, only this file and tests/linear_agent change. Nothing on a pasted key's way imports it (fc_linearapi.linear_gql does, once it
holds a sign-in).

A *thing* is a dict under GraphQL's names. A value may be a function of the field's arguments, called only when it is asked for.
ROOTS holds the resolver of each root field, FIELDS how each field of a kind is selected from a tool and read from its row."""
import re, threading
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
for _tool, _inputs in {
        "RetrieveEntities": ["entities.type", "entities.id", "selectByType"],
        "ListIssueLabels": ["view.type", "view.team.id", "includeGroups", "limit", "skip", "select"],
        "UpdateIssue": ["issue.id", "title", "priority", "state.id", "assignee.id", "milestone.id", "parent.id", "project.id", "labels.type", "labels.ids", "description.type", "description.value"],
        "CreateIssue": ["title", "description", "team.id", "project.id", "state.id", "labels.id", "priority", "milestone.id", "assignee.id", "parent.id"],
        "PostComment": ["body", "target.type", "target.id"],
        "DeleteComment": ["comment.id"],
        }.items():
    EXPECTED[_tool] = sorted({*EXPECTED.get(_tool, ()), *_inputs})  # another group may use the same tool

_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
INPUTS = {  # GraphQL's input -> (the tool's, whether it names a thing by its id, whether null clears it)
    "title": ("title", False, False), "priority": ("priority", False, False), "stateId": ("state", True, False), "assigneeId": ("assignee", True, True),
    "projectMilestoneId": ("milestone", True, True), "parentId": ("parent", True, True), "projectId": ("project", True, True)}
LABELS = ("labelIds", "addedLabelIds", "removedLabelIds")
_groups = {}  # a label's UUID -> the group it is in when a ticket takes only one of that group, else None

def forget(path, holder, ids):
    """The merge deletes this one: the reading group's makes the store of read tickets ask Linear again for `ids`."""

def _change(door, tool, arguments, ids):
    """Door.write, after which no read is answered from before it, however it ended. `ids`: the tickets it changes, none when they are not known."""
    try:
        answer = door.write(tool, arguments)
    finally:
        forget(door.path, door.holder, ids)
    if answer.get("success") is False:  # to confirm with the real server: whether an answer says so at all
        raise RuntimeError("Linear did not make this change, and gave no reason.")
    return answer

def _asks(field, **known):
    """Before anything is sent: a change is asked only for what its answer will hold, each of `known` with the fields inside it."""
    for f in field.tree:
        for name, names in ((f.name, known), *((part.name, known.get(f.name, ())) for part in f.tree)):
            if name not in names:
                raise Unknown(name)

def _uuid(door, id):
    return id if _UUID.fullmatch(id) else found(door, "Issue", id, {})["id"]

def _plain_inputs(given, others):
    """The tool's inputs for a ticket's fields in `given`; `others` are left to the caller, and one that nobody knows is refused."""
    out = {}
    for name, value in given.items():
        if name in others:
            continue
        if name not in INPUTS or value is None and not INPUTS[name][2]:
            raise Unknown(name)
        out[INPUTS[name][0]] = {"id": value} if INPUTS[name][1] and value is not None else value
    return out

def _every(door, id, name, select, more):
    """(the ticket, every thing of its list `name`), a window at a time. To confirm with the real server: that each such list takes a window."""
    out = []
    while True:
        row = found(door, "Issue", id, {**more, name: {"select": select, "offset": len(out), "limit": PAGE}})
        part, page = items(row[name]), row[name].get("page") if isinstance(row[name], dict) else {"hasMore": False}
        if not isinstance(page, dict) or not isinstance(page.get("hasMore"), bool) or page["hasMore"] and not part or any(key not in x for x in part for key in select):
            raise Changed
        out += part
        if not page["hasMore"]:
            return row, out

def _group_of(door, team, label):
    """The group of a label the team can use, when a ticket takes one label of it only."""
    if label not in _groups:  # to confirm with the real server: these fields, and that a group is listed beside its labels
        rows = door.pages("ListIssueLabels", {"view": {"type": "Team", "team": {"id": team}}, "includeGroups": True, "select": {"id": True, "groupType": True, "parent": {"select": {"id": True}}}})
        if any(name not in row for row in rows for name in ("id", "groupType", "parent")):
            raise Changed
        many = {row["id"] for row in rows if row["groupType"] == "multiSelect"}
        _groups.update({row["id"]: row["parent"]["id"] if row["parent"] and row["parent"]["id"] not in many else None for row in rows})
    if label not in _groups:
        raise RuntimeError("Compose does not find the label to add among the team's labels, so nothing was written.")
    return _groups[label]

def _label_steps(door, id, given):
    """(the ticket's UUID, the steps that change its labels). A whole list is compared with the labels the ticket was given out with, so one that
    compose never saw, or a person added since, stays. A step the ticket does not need is left out, and one that would push out a label is refused."""
    if any(not isinstance(given[name], list) for name in given) or "labelIds" in given and len(given) > 1:
        raise Unknown(next(iter(given)))
    row, now = _every(door, id, "labels", {"id": True, "name": True, "parent": {"select": {"id": True}}}, {"team": {"select": {"id": True}}})
    add, remove = given.get("addedLabelIds", []), given.get("removedLabelIds", [])
    if "labelIds" in given:
        seen = _memory().get(("labels", row["id"].lower()))
        if seen is None:
            raise RuntimeError("Read the ticket first: this command has not seen its labels, so nothing was written.")
        add, remove = [x for x in given["labelIds"] if x not in seen], [x for x in seen if x not in given["labelIds"]]
    have = {label["id"] for label in now}
    add, remove = [x for x in dict.fromkeys(add) if x not in have], [x for x in dict.fromkeys(remove) if x in have]
    grouped = {label["parent"]["id"]: label["name"] for label in now if label["parent"] and label["id"] not in remove}
    for label in add if grouped else ():
        if (group := _group_of(door, row["team"]["id"], label)) in grouped:
            raise RuntimeError(f"The ticket has the label {grouped[group]}, and it takes only one of that group, so nothing was written. Read it again and repeat the change.")
    return row["id"], [{"type": how, "ids": ids} for how, ids in (("remove", remove), ("add", add)) if ids]

@root("issueUpdate", "mutation")
def _issue_update(door, field):
    _asks(field, success=())
    id, given = field.arguments["id"], field.arguments["input"]
    sent, labels = _plain_inputs(given, ("description", *LABELS)), {name: given[name] for name in LABELS if name in given}
    if labels:
        id, steps = _label_steps(door, id, labels)
        sent.update({"labels": steps} if steps else {})
    if "description" in given:  # last, so that as little time as can be is between the look at the text and its replacement
        id = check(door, "Issue", id)
        sent["description"] = [{"type": "replace", "value": given["description"] or ""}]
    if sent:
        id = _uuid(door, id)
        _change(door, "UpdateIssue", {"issue": {"id": id}, **sent}, [id])
    if "labelIds" in given:
        _memory()["labels", id.lower()] = list(given["labelIds"])  # a later write counts from this one
    return {"success": True}

@root("issueCreate", "mutation")
def _issue_create(door, field):
    _asks(field, success=(), issue=("id", "identifier"))
    given = field.arguments["input"]
    sent = {name: value for name, value in _plain_inputs(given, ("teamId", "description", "labelIds")).items() if value is not None}  # a new ticket has nothing to clear
    if not given.get("teamId"):
        raise Unknown("teamId")
    sent["team"] = {"id": given["teamId"]}
    sent.update({"description": given["description"]} if given.get("description") else {})
    sent.update({"labels": [{"id": label} for label in given["labelIds"]]} if given.get("labelIds") else {})
    answer = _change(door, "CreateIssue", sent, [])
    for made in (answer.get("issue"), answer):  # to confirm with the real server: where the answer holds the new ticket
        if isinstance(made, dict) and all(isinstance(made.get(name), str) and made[name] for name in ("id", "identifier")):
            return {"success": True, "issue": {"id": made["id"], "identifier": made["identifier"]}}
    raise ConnectionError("Linear took the new ticket, but its answer does not name it, so look for it in Linear before creating it again")

@root("commentCreate", "mutation")
def _comment_create(door, field):
    _asks(field, success=())
    given = field.arguments["input"]
    if extra := set(given) ^ {"issueId", "body"}:
        raise Unknown(min(extra))
    id = _uuid(door, given["issueId"])
    _change(door, "PostComment", {"body": given["body"], "target": {"type": "Issue", "id": id}}, [id])
    return {"success": True}

@root("commentDelete", "mutation")
def _comment_delete(door, field):
    _asks(field, success=())
    _change(door, "DeleteComment", {"comment": {"id": field.arguments["id"]}}, [])
    return {"success": True}


# ---------- group: comments, projects, milestones, documents ----------
