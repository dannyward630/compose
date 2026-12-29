"""Linear for a workspace that is signed in in the browser: compose's own GraphQL questions, answered with the tools of Linear's server for
agents, in the shape they ask for. This is the ONE module that knows a tool's name, its inputs and how its answer is read: after a change
by Linear, only this file and tests/linear_agent change. Nothing on a pasted key's way imports it (fc_linearapi.linear_gql does, once it
holds a sign-in).

A *thing* is a dict under GraphQL's names. A value may be a function of the field's arguments, called only when it is asked for.
ROOTS holds the resolver of each root field, FIELDS how each field of a kind is selected from a tool and read from its row."""
import re
import fc_linearmcp, fc_lineargql, fc_linearstore

Unknown, Refused = fc_lineargql.Unknown, fc_linearmcp.Refused
PAGE = 50    # the most rows a listing tool gives at once
BATCH = 10   # the most things RetrieveEntities takes at once
CHANGED = "Linear changed how its tools work, and this compose is older than that change. Update compose, or use a key meanwhile."

ROOTS = {}     # (operation, root field) -> resolver(door, field): the thing, the whole list of a connection, or None
FIELDS = {}    # kind, as RetrieveEntities names it -> {GraphQL name: (the tool's name, True or the nested selection, read(value, row, door))};
               # the tool's name is None for a field made of several, and the selection then a function that gives all of them by name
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

    def pages(self, tool, arguments, most=PAGE, enough=None):
        """Every row a listing tool has, from all its pages, or up to the page with a row that is `enough`. Each page begins with the last row of the one before: when it is another one, the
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
                if not page["hasMore"] or enough and any(map(enough, found)):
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
            out = merged(out, {name: how(f) if callable(how) else how})
        elif callable(how):
            out = merged(out, how(f))
    return out

def merged(a, b):
    """One selection of what the selections `a` and `b` ask for: two fields of a question can come from one of a tool."""
    out = dict(a)
    for name, how in b.items():
        have = out.get(name)
        if isinstance(have, dict) and isinstance(how, dict):
            out[name] = {**have, **how, **({"select": merged(have["select"], how["select"])} if "select" in have and "select" in how else {})}
        else:
            out[name] = have if isinstance(have, dict) else how
    return out

def thing(kind, row, door):
    """The row of a tool as a thing of `kind`: each field is read when it is asked for, and one that was selected and is not there is Changed.
    A `read` that gives a function is called with the field's arguments: a connection that takes a filter."""
    def value(name, how, read):
        def get(arguments):
            if name and name not in row:
                raise Changed
            out = read(row.get(name), row, door)
            return out(arguments) if callable(out) else out
        return get
    return row and {field: value(*spec) for field, spec in FIELDS[kind].items()}

def plain(value, row, door):
    return value

def altered(listed, needed=None):
    """The tools of EXPECTED, or of `needed`, that the server's list no longer has as compose uses them. Task 6 fills this in."""
    names = {t.get("name") for t in listed}
    return [t for t in (needed or EXPECTED) if t not in names]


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
    return fc_lineargql.shaped((root,), None, lambda of, name, arguments: ROOTS[question.operation, name](door, root) if of is None else _field(of, name, arguments))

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
for _tool, _inputs in {
        "RetrieveEntities": ["entities.type", "entities.id", "selectByType"], "ListDocuments": ["parent.type", "parent.id", "limit", "skip", "select"],
        "ListIssueLabels": ["view.type", "view.team.id", "includeGroups", "limit", "skip", "select"], "GetCurrentUser": ["select"], "ListUsers": ["orderBy", "limit", "skip", "select"],
        "ListIssues": ["view.type", "view.projectId", "view.userId", "view.facet", "archiveMode", "orderBy", "orderDirection", "limit", "skip", "select"]}.items():
    EXPECTED[_tool] = sorted({*EXPECTED.get(_tool, ()), *_inputs})  # another group may use the same tool

# To confirm with the real server, all down to FIELDS["Issue"]: the names and forms of an issue's fields. What is not as it is written here is Changed.
TYPES = {t: t for t in ("triage", "backlog", "unstarted", "started", "completed", "canceled")}
TYPES["duplicate"] = "canceled"  # as the ordinary API has it, and fc_tasks.state_name counts on it
# A relation's type as this issue sees it, without "is" and in small letters: (the ordinary API's list that holds it, its type there). A bare
# "blocks" is refused: it may not be this issue that does it, and a blocker read the wrong way round starts work too early. Another kind is left out.
SEEN_AS = {"blocking": ("relations", "blocks"), "blockedby": ("inverseRelations", "blocks"), "duplicateof": ("relations", "duplicate"),
           "duplicatedby": ("inverseRelations", "duplicate"), "relatedto": ("relations", "related"), "related": ("relations", "related")}
LISTED_LABELS = {"offset": 0, "limit": PAGE, "select": {"id": True, "name": True, "parent": {"select": {"id": True, "name": True}}}}
PERSON = {"select": {"id": True, "name": True, "displayName": True, "email": True}}
COMMENT = {"id": True, "body": True, "createdAt": True, "author": {"select": {"name": True}}}

# ----- the safe edit; the frame's section gets this from the writing group, and then it goes from here
_given = {}  # (kind, id) -> the text this process was last given

def gave(kind, id, text):
    _given[kind, id] = text or ""
# -----

def _nodes(connection):
    """What is selected of each thing of a connection."""
    return next((part.tree for part in connection.tree if part.name == "nodes"), ())

def _with(row, *names):
    """`row`, when it holds all of `names`."""
    if not isinstance(row, dict) or any(name not in row for name in names):
        raise Changed
    return row

def _part(*names):
    """The reader of a thing inside a row, of which only `names` are used, or None for none."""
    return lambda value, row, door: value and {name: _with(value, *names)[name] for name in names}

def _all(value):
    """The things of a list inside a row, when the row holds all of them."""
    if isinstance(value, dict) and (value.get("page") or {}).get("hasMore") is not False:
        raise Changed
    return items(value)

def _state(value, row, door):
    if _with(row, "status", "statusType")["statusType"] not in TYPES or not isinstance(row["status"], str):
        raise Changed
    return {"name": row["status"], "type": TYPES[row["statusType"]]}

def _description(value, row, door):
    # To confirm with the real server, first in the proof: that a long text comes whole, since a text is asked for in its "default presentation"
    if value is not None and not isinstance(value, str):
        raise Changed
    return value

def _given_out(issue):
    """A ticket that a question asks for itself: its text, once given, is the one an edit is made from. That of a parent, a child or a blocker is not:
    it would take the place of the one that was read before."""
    def text(arguments):
        value = issue["description"](arguments)
        gave("Issue", issue["id"]({}), value)
        return value
    return {**issue, "description": text}

def _searchable(value, row, door):
    return f"{_with(row, 'title', 'description')['title']} {row['description'] or ''}"

def _issue_labels(value, row, door):
    out = []
    for label in _all(value):
        parent = _part("id", "name")(_with(label, "id", "name", "parent")["parent"], label, door)
        if parent and label["name"].lower().startswith(parent["name"].lower() + "/"):  # a label's name is without its group's
            raise Changed
        out.append({"id": label["id"], "name": label["name"], "parent": parent})
    return out

def _children(f):
    return {"offset": 0, "limit": PAGE, "select": {**select("Issue", _nodes(f)), "archivedAt": True, "createdAt": True}}

def _newest(rows):
    """In the order the ordinary API gives a list."""
    return sorted(rows, key=lambda row: _with(row, "createdAt")["createdAt"], reverse=True)

def _alive(row):
    """Whether the ordinary API lists the issue when it is not asked for the archived ones."""
    return not row.get("trashed") and _with(row, "archivedAt")["archivedAt"] is None

def _related(f):
    other = [part for part in _nodes(f) if part.name in ("issue", "relatedIssue")]
    return {"offset": 0, "limit": PAGE, "select": {"type": True, "issue": {"select": select("Issue", [x for part in other for x in part.tree])}}}

def _relations(connection):
    here, there = ("issue", "relatedIssue") if connection == "relations" else ("relatedIssue", "issue")
    def read(value, row, door):
        out = []
        for r in _all(value):
            word = re.sub(r"[^a-z]|^is", "", str(_with(r, "type", "issue")["type"]).lower())
            if word not in SEEN_AS and "block" in word:
                raise Changed
            held, type = SEEN_AS.get(word, (None, None))
            if held == connection:
                ids = {here: row["id"], there: _with(r["issue"], "id")["id"]}  # the tools name no relation, so its id is this: issueRelationDelete takes it apart
                out.append({"id": f"{type}:{ids['issue']}:{ids['relatedIssue']}", "type": type, here: thing("Issue", row, door), there: thing("Issue", r["issue"], door)})
        return out
    return "relations", _related, read

def _comments(value, row, door):
    """An issue's comments and the replies to them, which the ordinary API gives in one list."""
    out = []
    for c in _all(value):
        for one in (c, *_all(_with(c, "replies")["replies"])):
            _with(one, *COMMENT)
            out.append({**{name: one[name] for name in ("id", "body", "createdAt")}, "user": _part("name")(one["author"], one, door)})
    return _newest(out)

def _project_in(value, row, door):
    """The project of an issue. Its documents are a list, and then each read by itself, so that a text is whole; no edit starts from them."""
    names = ("title", "content", "url", "createdAt", "updatedAt")
    def documents(arguments):
        ids = [_with(d, "id")["id"] for d in door.pages("ListDocuments", {"parent": {"type": "Project", "id": value["id"]}, "select": {"id": True}})]
        found = [_with(d, *names) for d in door.entities("Document", ids, {"id": True, **{name: True for name in names}}) if d and not d.get("trashed")]
        return [{name: d[name] for name in names} for d in _newest(found)]
    return value and {**_part("id", "name")(value, row, door), "documents": documents}

def _team_in(value, row, door):
    team = _with(value, "id", "name", "issueStates")
    def labels(arguments):
        kept = door.__dict__.setdefault("team_labels", {})  # one question may ask the same team for many issues
        if team["id"] not in kept:
            names = {"id": True, "name": True, "isGroup": True, "groupType": True, "parent": LISTED_LABELS["select"]["parent"]}
            view = {"type": "Team", "team": {"id": team["id"]}}
            kept[team["id"]] = [_with(l, *names) for l in door.pages("ListIssueLabels", {"view": view, "includeGroups": True, "select": names})]
        return [l for l in kept[team["id"]] if fc_lineargql.passes(l, arguments.get("filter"))]
    def states(arguments):
        found = [_with(s, "id", "name", "stateType", "position") for s in _all(team["issueStates"])]
        if any(s["stateType"] not in TYPES for s in found):
            raise Changed
        return [{"id": s["id"], "name": s["name"], "type": TYPES[s["stateType"]], "position": s["position"]} for s in found]
    return {"id": team["id"], "name": team["name"], "states": states, "labels": labels}

ATTACHMENT = ("id", "title", "sourceType", "url")
FIELDS["Issue"] = {
    **{name: (name, True, plain) for name in ("id", "identifier", "title", "url", "createdAt", "updatedAt", "archivedAt")},
    "description": ("description", True, _description),
    "searchableContent": (None, lambda f: {"title": True, "description": True}, _searchable),
    "state": (None, lambda f: {"status": True, "statusType": True}, _state),
    "labels": ("labels", LISTED_LABELS, _issue_labels),
    "parent": ("parentIssue", lambda f: {"select": select("Issue", f.tree)}, lambda value, row, door: thing("Issue", value, door)),
    "children": ("subIssues", _children, lambda value, row, door: [thing("Issue", child, door) for child in _newest(_all(value)) if _alive(child)]),
    "relations": _relations("relations"), "inverseRelations": _relations("inverseRelations"),
    "project": ("project", {"select": {"id": True, "name": True}}, _project_in),
    "team": ("team", {"select": {"id": True, "name": True, "issueStates": {"select": {"id": True, "name": True, "stateType": True, "position": True}}}}, _team_in),
    "projectMilestone": ("projectMilestone", {"select": {"id": True, "name": True}}, _part("id", "name")),
    "assignee": ("assignee", PERSON, _part(*PERSON["select"])),
    "comments": ("comments", {"offset": 0, "limit": PAGE, "select": {**COMMENT, "replies": {"select": COMMENT}}}, _comments),
    "attachments": ("attachments", {"offset": 0, "limit": PAGE, "select": {name: True for name in ATTACHMENT}},
                    lambda value, row, door: [_part(*ATTACHMENT)(a, row, door) for a in _all(value)])}

def _read(door, ids, selection):
    """The rows of the issues `ids`, None for one Linear does not have, each list inside them whole. Every text of a ticket that is given out
    comes from here, so that two reads of the same text are equal."""
    found = door.entities("Issue", ids, selection)
    for row in found:
        if row:
            _complete(door, row, selection)
    return found

def _complete(door, row, selection):
    """Read what is left of each list that `row`, and what is in it, holds only a window of."""
    for name, how in selection.items():
        inside = how.get("select") if isinstance(how, dict) else None
        if not inside:
            continue
        value = _with(row, name)[name]
        if "limit" in how:
            value = row[name] = _rest(door, _with(row, "id")["id"], name, how, value)
        for part in value if isinstance(value, list) else items(value) if isinstance(value, dict) and "items" in value else [value]:
            if part is not None:
                _complete(door, _with(part), inside)

def _rest(door, id, name, how, value):
    """Every thing of the list `name` of the issue `id`, of which `value` is the first window. A list that moved between two windows is read again."""
    def window(at):
        [row] = door.entities("Issue", [id], {"id": True, name: {**how, "offset": at}})
        return _with(row, name)[name]
    def count(value):
        """(how many things the list has, whether more follow this window). To confirm with the real server: that both are always said."""
        page = value.get("page") if isinstance(value, dict) else None
        if not isinstance(page, dict) or type(page.get("hasMore")) is not bool or type(page.get("totalCount")) is not int:
            raise Changed
        return page["totalCount"], page["hasMore"]
    for again in range(3):
        value = window(0) if again else value
        found, (total, more) = list(items(value)), count(value)
        while more:
            value = window(len(found))
            now, more = count(value)
            if now != total or not items(value):
                break
            found += items(value)
        ids = {(x.get("type"), _with(x["issue"] if "issue" in x else x, "id")["id"]) for x in found}
        if not more and len(ids) == len(found) == total:
            return found
    raise RuntimeError("What was asked for kept changing in Linear while it was read, so it was not read whole. Try again in a moment.")

@root("issue")
def _issue(door, field):
    [row] = _read(door, [field.arguments["id"]], select("Issue", field.tree))
    if not row:
        raise RuntimeError("Entity not found: Issue")  # the ordinary API's own words, which callers compare
    return _given_out(thing("Issue", row, door))

# ----- lists of issues
FACTS = select("Issue", [fc_lineargql.Field(name, {}, (fc_lineargql.Field("identifier", {}, ()),) if name == "parent" else ()) for name in (
    "id", "identifier", "title", "url", "state", "labels", "parent", "project", "createdAt", "updatedAt", "archivedAt")])  # what a list is chosen by, and the store keeps
MORE = {"description": True, "relations": {"offset": 0, "limit": PAGE, "select": {"type": True, "issue": {"select": {"id": True, "identifier": True}}}}}  # what it keeps once asked for

def _covered(asked, held):
    """Whether a row selected with `held` has all that the selection `asked` wants."""
    return all(name in held and ("select" not in how or _covered(how["select"], held[name]["select"]) if isinstance(how, dict) else True) for name, how in asked.items())

def _fields_of(filter):
    """The fields a filter looks at, as if they had been selected."""
    out = []
    for key, want in filter.items():
        if key in ("and", "or"):
            out += [f for w in want for f in _fields_of(w)]
        elif key == "some":
            out += _fields_of(want)
        elif isinstance(want, dict):
            out.append(fc_lineargql.Field(key, {}, (*_fields_of(want), *((fc_lineargql.Field("identifier", {}, ()),) if key == "parent" else ()))))
    return out

def _facts(door, issue, fields):
    """The thing `issue` as fc_lineargql.passes takes it: the values of `fields`, and always its identifier, by which a filter may name it."""
    out = {"id": issue["id"]({}), "identifier": issue["identifier"]({})}
    for f in fields:
        value = _field(issue, f.name, {})
        if f.name == "parent" and value:
            value = {**(out.get("parent") or {}), **_facts(door, value, f.tree)}
        elif value and any(x.name == "isMe" for x in f.tree):
            value = {**value, "isMe": value["id"] == _me(door)}
        out[f.name] = value
    return out

def _me(door):
    if not hasattr(door, "me"):
        door.me = _with(door.read("GetCurrentUser", {"select": {"id": True}}).get("user"), "id")["id"]
    return door.me

def _ids(filter, *path):
    """The ids that a filter wants at `path`, or None when it does not name them there."""
    for key in path:
        filter = filter.get(key) if isinstance(filter, dict) else None
    ids = filter.get("in", [filter["eq"]] if "eq" in filter else None) if isinstance(filter, dict) else None
    if ids is not None and (not isinstance(ids, list) or None in ids):
        raise Unknown(path[-1])
    return ids and list(dict.fromkeys(ids)) if ids else ids

def _views(door, filter):
    """The views that hold every issue the filter can pass: those of the people it names as assignees, or the one of all issues."""
    who = filter.get("assignee")
    if who == {"isMe": {"eq": True}}:
        people = [_me(door)]
    else:
        names = {name: True for name in PERSON["select"]}
        people = [p["id"] for p in door.pages("ListUsers", {"orderBy": "createdAt", "select": names}) if fc_lineargql.passes(_with(p, *names), who)] if who else []
    return [{"type": "User", "userId": id, "facet": "assigned"} for id in people] or [{"type": "All"}]  # nobody active: the list of people lacks who left

@root("issues")
def _issues(door, field):
    if extra := set(field.arguments) - {"filter", "first", "after", "includeArchived"}:
        raise Unknown(min(extra))
    filter, archived = field.arguments.get("filter") or {}, field.arguments.get("includeArchived")
    asked, looked_at = select("Issue", _nodes(field)), select("Issue", _fields_of(filter))
    whole = merged(merged(asked, looked_at), {name: True for name in ("identifier", "archivedAt", "createdAt")})

    def passing(rows, by=filter):
        fields = _fields_of(by)
        found = [thing("Issue", row, door) for row in _newest(row for row in rows if row) if _alive(row) or archived and not row.get("trashed")]
        return [_given_out(t) for t in found if fc_lineargql.passes(_facts(door, t, fields), by)]

    ids, parents, grandparents, projects = _ids(filter, "id"), _ids(filter, "parent", "id"), _ids(filter, "parent", "parent", "id"), _ids(filter, "project", "id")
    if ids is not None or parents is not None or grandparents is not None:
        if archived:
            raise Unknown("includeArchived")
        if ids is not None:
            return passing(_read(door, ids, whole))
        inside = lambda selection: {"id": True, "subIssues": {"offset": 0, "limit": PAGE, "select": selection}}
        rows = _read(door, parents, inside(whole)) if parents is not None else _read(door, grandparents, inside(inside(whole)))
        for _ in range(1 if parents is not None else 2):
            rows = [child for row in rows if row for child in items(row["subIssues"])]
        return passing(rows)
    if projects and not _covered(asked, FACTS):
        return [t for id in projects for t in _of_project(door, id, filter, whole, passing)]
    listed = merged(FACTS, looked_at)  # a text in it is searched here and never given out
    views = [{"type": "Project", "projectId": id} for id in projects] if projects else _views(door, filter)
    found = passing([row for view in views for row in door.pages("ListIssues", {
        "view": view, "archiveMode": "all" if archived else "active", "orderBy": "createdAt", "orderDirection": "ASC", "select": listed})])
    return found if _covered(asked, FACTS) else passing(_read(door, [t["id"]({}) for t in found], whole))

def _of_project(door, project, filter, whole, passing):
    """The issues of `project` that pass, with their texts, or whatever else is asked of them. Which there are is told by the store when the question is about the
    whole project (`prd`, `ground`) or asks for blockers (the delivery plan, the factory), else by every page of Linear's list. Blockers with their
    states are read now, and the issues chosen by that once more: no updatedAt is known to tell of a new relation or label."""
    kept = {name: how for name, how in MORE.items() if name in whole}
    now = not _covered(whole, {**FACTS, **kept})
    store = _store(door, project, whole=not now and set(filter) != {"project"})
    ids = [t["id"]({}) for t in passing(store.rows.values(), {key: want for key, want in filter.items() if _covered(select("Issue", _fields_of({key: want})), FACTS)})]
    if not now:
        store.fill(ids, tuple(kept))
        return passing([store.rows.get(id) for id in ids])
    rows = _read(door, ids, merged(whole, {"project": FACTS["project"]}))
    store.gone([id for id, row in zip(ids, rows) if not _in(project, row)])
    return passing(rows)

def _in(project, row):
    return row and not row.get("trashed") and (_with(row, "project")["project"] or {}).get("id") == project

def _store(door, project, whole):
    if not fc_linearstore.UUID.fullmatch(str(project)):
        raise Unknown(project)
    def timed(row):
        try:
            fc_linearstore.when(_with(row, *FACTS)["updatedAt"])  # to confirm with the real server: a full time with its zone, by which changes are found
        except ValueError:
            raise Changed from None
        return row
    def listed(by, direction, enough):
        return [timed(row) for row in door.pages("ListIssues", {
            "view": {"type": "Project", "projectId": project}, "archiveMode": "all", "orderBy": by, "orderDirection": direction, "select": FACTS}, enough=enough)]
    def read(ids, names):
        return [timed(row) if _in(project, row) else None for row in _read(door, ids, {**FACTS, **{name: MORE[name] for name in names}})]
    return fc_linearstore.Store(door.path, door.holder, project, [FACTS, MORE], listed, read, whole)

@root("comment")
def _comment(door, field):
    raise RuntimeError("Linear does not show which ticket a comment is in through a browser sign-in, so delete the comment in Linear.")


# ---------- group: writing tickets and relations ----------


# ---------- group: comments, projects, milestones, documents ----------
