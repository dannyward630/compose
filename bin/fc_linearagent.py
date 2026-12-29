"""Linear for a workspace that is signed in in the browser: compose's own GraphQL questions, answered with the tools of Linear's server for
agents, in the shape they ask for. This is the ONE module that knows a tool's name, its inputs and how its answer is read: after a change
by Linear, only this file and tests/linear_agent change. Nothing on a pasted key's way imports it (fc_linearapi.linear_gql does, once it
holds a sign-in).

A *thing* is a dict under GraphQL's names. A value may be a function of the field's arguments, called only when it is asked for.
ROOTS holds the resolver of each root field, FIELDS how each field of a kind is selected from a tool and read from its row."""
import collections, re, sys, threading
import fc_linearmcp, fc_lineargql, fc_linearwait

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

    def replace(self, kind, id, new, tool, arguments):
        """As `write`, for a change that puts `new` in the place of the text of the thing with this UUID: every time it is about to leave, `check`
        looks whether that is still the text the edit was made from. One reading is good for one edit, since Linear may keep a text otherwise
        than it was written."""
        read = _memory().pop((kind, id.lower()), [])
        answer = self._call(tool, arguments, True, lambda: check(self, kind, id, read, new))
        _memory()["replaced", kind, id.lower()] = read[-1]
        return answer

    def _call(self, tool, arguments, write, before=None):
        try:
            return fc_linearmcp.call(self.path, self.holder, tool, arguments, write, self.deadline, before)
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
TEXTS = {"Issue": ("description", "ticket"), "Document": ("content", "document"), "Project": ("content", "project")}  # kind -> (the tool's field with its text, a person's word)
_given = threading.local()  # each thread edits what it read itself: another's later read must not vouch for its edit

def _memory():
    return _given.__dict__.setdefault("out", {})

def gave(kind, id, text):
    """Remember that `text`, as the tool gave it, is what the thing with this UUID was given out with. Only for what a question asks for by itself, or
    a row of its list: never for a child, a parent or a blocker inside another thing, for no edit is made from that."""
    at, text = (kind, id.lower()), text or ""
    stale = _memory().get(("replaced", *at))  # Linear may serve the text from before our own write for a while
    _memory()[at] = [t for t in _memory().get(at, []) if t not in (text, stale)] + [text]

def found(door, kind, id, select):
    """The row of the one thing `id` names, with everything selected in it."""
    row = door.entities(kind, [id], {"id": True, **select})[0]
    if not row:
        raise RuntimeError(f"Entity not found: {kind}")
    if any(name not in row for name in ("id", *select)):
        raise Changed
    return row

def _empty(part):
    """Whether the first lines of a text, asked for as a window, say that there is no text. To confirm with the real server: its form."""
    if isinstance(part, dict) and isinstance(part.get("page"), dict):
        inside = [v for k, v in part.items() if k != "page"]
        return part["page"].get("hasMore") is False and not part["page"].get("totalCount") and not any(inside)
    return part is None or part == ""

def _holds(new, old, now):
    """Whether `new` keeps what is different between the readings `old` and `now`, line by line: then it loses nothing, whichever it was made from."""
    was, there, will = (collections.Counter(line for line in t.split("\n") if line.strip()) for t in (old, now, new))
    moved = [line for line in was | there if was[line] != there[line]]
    return bool(moved) and all(will[line] >= there[line] if there[line] > was[line] else will[line] <= there[line] for line in moved)

def check(door, kind, id, read, new):
    """Raise TextChanged unless the text of a thing is still the one last given out, of all those in `read`, and `new` was made from it."""
    name, word = TEXTS[kind]
    row = door.entities(kind, [id], {"id": True, name: True, **({"identifier": True} if kind == "Issue" else {})})[0]
    if not row:
        raise RuntimeError(f"Entity not found: {kind}")
    now, which = row.get(name), row.get("identifier") or f"The {word}"
    if not isinstance(now, (str, type(None))):
        raise Changed
    if not now and not _empty(found(door, kind, id, {name: {"offset": 0, "limit": PAGE}})[name]):  # it was left out of the answer; more lines than one, for the first may be blank
        raise Changed
    if not read:
        raise fc_linearwait.TextChanged(f"Read {row.get('identifier') or 'the ' + word} first: this command has not seen its text, so nothing was written.")
    if read[-1] != (now or "") or not all(_holds(new, old, read[-1]) for old in read[:-1]):
        raise fc_linearwait.TextChanged(f"{which} changed meanwhile, so nothing was written. Read it again and repeat the edit.")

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
        "UpdateIssue": ["issue.id", "title", "priority", "state.id", "assignee.id", "milestone.id", "parent.id", "project.id", "labels.type", "labels.ids", "description.type", "description.value",
                        "issueRelations.isBlocking", "issueRelations.isBlockedBy", "issueRelations.isRelatedTo", "issueRelations.isDuplicateOf", "issueRelations.unrelatedTo"],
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

def _change(door, tool, arguments, ids, text=None):
    """Door.write, or Door.replace for a new `text` of the one ticket, after which no read is answered from before it, however it ended. `ids`: the
    tickets it changes, none when they are not known."""
    try:
        answer = door.write(tool, arguments) if text is None else door.replace("Issue", ids[0], text, tool, arguments)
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
        if not isinstance(page, dict) or not isinstance(page.get("hasMore"), bool) or page["hasMore"] and not part or any(not isinstance(x, dict) or key not in x for x in part for key in select):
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

def _one_of_a_group(door, which, team, add, has):
    """Refuse the labels `add` when a ticket ends with two of a group that gives it only one; `has`: a group -> words for the label it has of it."""
    for label in add if has or len(add) > 1 else ():
        if (group := _group_of(door, team, label)) in has:
            raise RuntimeError(f"{which} can have only one label of a group, and this would give it two{has[group]}, so nothing was written.")
        has.update({group: ""} if group else {})

def _label_steps(door, id, given):
    """(the ticket's UUID, the steps that change its labels). A whole list is compared with the labels the ticket was given out with, so one that
    compose never saw, or a person added since, stays. A step the ticket does not need is left out, and one that would push out a label is refused."""
    if any(not isinstance(given[name], list) for name in given) or "labelIds" in given and len(given) > 1:
        raise Unknown(next(iter(given)))
    row, now = _every(door, id, "labels", {"id": True, "name": True, "parent": {"select": {"id": True}}}, {"identifier": True, "team": {"select": {"id": True}}})
    if not isinstance(row["team"], dict) or not row["team"].get("id") or any(l["parent"] is not None and not (isinstance(l["parent"], dict) and l["parent"].get("id")) for l in now):
        raise Changed
    add, remove = given.get("addedLabelIds", []), given.get("removedLabelIds", [])
    if "labelIds" in given:
        seen = _memory().get(("labels", row["id"].lower()))
        if seen is None:
            raise RuntimeError(f"Read {row['identifier']} first: this command has not seen its labels, so nothing was written.")
        add, remove = [x for x in given["labelIds"] if x not in seen], [x for x in seen if x not in given["labelIds"]]
    have = {label["id"] for label in now}
    add, remove = [x for x in dict.fromkeys(add) if x not in have], [x for x in dict.fromkeys(remove) if x in have]
    _one_of_a_group(door, row["identifier"], row["team"]["id"], add, {label["parent"]["id"]: f" (it has {label['name']})" for label in now if label["parent"] and label["id"] not in remove})
    return row["id"], [{"type": how, "ids": ids} for how, ids in (("remove", remove), ("add", add)) if ids]

@root("issueUpdate", "mutation")
def _issue_update(door, field):
    _asks(field, success=())
    id, given = field.arguments["id"], field.arguments["input"]
    sent, labels = _plain_inputs(given, ("description", *LABELS)), {name: given[name] for name in LABELS if name in given}
    if labels:
        id, steps = _label_steps(door, id, labels)
        sent.update({"labels": steps} if steps else {})
    text = (given["description"] or "") if "description" in given else None
    if text is not None:
        sent["description"] = [{"type": "replace", "value": text}]
    if sent:
        id = _uuid(door, id)
        _change(door, "UpdateIssue", {"issue": {"id": id}, **sent}, [id], text)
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
    _one_of_a_group(door, "A ticket", given["teamId"], list(dict.fromkeys(given.get("labelIds") or ())), {})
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

RELATIONS = {  # a relation as a ticket shows it, without "is" and in small letters -> (GraphQL's type, whether the ticket is its `issue`). To confirm
    # with the real server; a bare "blocks" or "duplicate" does not say which of the two does it, and is not taken
    "blocking": ("blocks", True), "blockedby": ("blocks", False), "relatedto": ("related", True), "related": ("related", True),
    "duplicateof": ("duplicate", True), "duplicatedby": ("duplicate", False), "similar": ("similar", True)}
PUT_BACK = {("blocks", True): ("isBlocking", "blocks"), ("blocks", False): ("isBlockedBy", "is blocked by"), ("related", True): ("isRelatedTo", "is related to")}

def relation(shown):
    """What RELATIONS says of a relation's type as a ticket shows it: "blockedBy", "Blocked by", "is_blocked_by"."""
    if (known := RELATIONS.get(re.sub(r"[^a-z]|^is", "", str(shown).lower()))) is None:
        raise Changed
    return known

def relation_id(type, issue, related):
    """The id the door gives out for a relation, since the tools have none: GraphQL's type and the UUIDs of its `issue` and its `relatedIssue`.
    Whoever reads relations gives this one, and issueRelationDelete takes it apart."""
    return f"{type}:{issue}:{related}"

@root("issueRelationCreate", "mutation")
def _relation_create(door, field):
    _asks(field, success=())
    given = field.arguments["input"]
    if extra := set(given) ^ {"issueId", "relatedIssueId", "type"}:
        raise Unknown(min(extra))
    how = {"blocks": "isBlocking", "duplicate": "isDuplicateOf"}.get(given["type"])
    if not how:
        raise Unknown(given["type"])
    a, b = _uuid(door, given["issueId"]), _uuid(door, given["relatedIssueId"])
    _change(door, "UpdateIssue", {"issue": {"id": a}, "issueRelations": [{how: b}]}, [a, b])  # both: a duplicate may move to another state
    return {"success": True}

@root("issueRelationDelete", "mutation")
def _relation_delete(door, field):
    """Linear only takes off every relation between two tickets at once, so what else is between them is put back after. What cannot be put back
    as it was (a duplicate moves its ticket to another state) keeps the whole change from being sent."""
    _asks(field, success=())
    type, a, b = (*str(field.arguments["id"]).split(":"), "", "")[:3]
    if not (_UUID.fullmatch(a) and _UUID.fullmatch(b)):
        raise Unknown(field.arguments["id"])
    row, shown = _every(door, a, "relations", {"type": True, "issue": {"select": {"id": True, "identifier": True}}}, {"identifier": True})
    if any(r["issue"] is not None and not (isinstance(r["issue"], dict) and r["issue"].get("id")) for r in shown):
        raise Changed
    between = [r for r in shown if r["issue"] and r["issue"]["id"].lower() == b.lower()]
    others = [relation(r["type"]) for r in between]
    if (type, True) not in others:
        raise RuntimeError("Entity not found: IssueRelation")
    others.remove((type, True))
    one, other = row["identifier"], between[0]["issue"].get("identifier") or "the other ticket"
    if any(o not in PUT_BACK for o in others):
        raise RuntimeError(f"{one} and {other} have another relation too, which Compose could not put back after this one is taken off, so nothing was changed. Take it off in Linear.")
    rest = " and ".join(f"{one} {PUT_BACK[o][1]} {other}" for o in others)
    gone = False
    try:
        _change(door, "UpdateIssue", {"issue": {"id": a}, "issueRelations": [{"unrelatedTo": b}]}, [a, b])
        gone = True
        if others:
            _change(door, "UpdateIssue", {"issue": {"id": a}, "issueRelations": [{PUT_BACK[o][0]: b} for o in others]}, [a, b])
    except (OSError, RuntimeError, KeyboardInterrupt) as e:
        if not rest or not gone and isinstance(e, RuntimeError):  # nothing else was between them, or nothing was sent
            raise
        said = f"The relation {'was' if gone else 'may have been'} taken off, and another one with it that may be missing now. Look in Linear, and add it if it is: {rest}"
        if isinstance(e, KeyboardInterrupt):
            print(said, file=sys.stderr)
            raise
        raise (ConnectionError if isinstance(e, OSError) else RuntimeError)(f"{said} ({e})") from e
    return {"success": True}


# ---------- group: comments, projects, milestones, documents ----------
