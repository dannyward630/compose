"""Tickets as they are read, for a workspace that is signed in in the browser (fc_linearagent)."""
import fc_lineardoor, fc_linearedits, fc_lineargql, fc_linearstore, fc_lineartags, fc_linearteams

Unknown, Changed, FIELDS, PAGE = fc_lineardoor.Unknown, fc_lineardoor.Changed, fc_lineardoor.FIELDS, fc_lineardoor.PAGE
expect, ID, TEXT = fc_lineardoor.expect, fc_lineardoor.ID, fc_lineardoor.TEXT
root, select, merged, thing, plain, items, nodes, every, field_of = (
    fc_lineardoor.root, fc_lineardoor.select, fc_lineardoor.merged, fc_lineardoor.thing, fc_lineardoor.plain, fc_lineardoor.items, fc_lineardoor.nodes,
    fc_lineardoor.whole, fc_lineardoor.field_of)

# To confirm with the real server: the fields of an attachment, a milestone and an assignee, which no ticket had that was looked at. What is not as it is written here is Changed.
LISTED_LABELS = {"offset": 0, "limit": PAGE, "select": {"id": True, "name": True, "group": {"select": {"id": True, "name": True}}}}
PERSON = {"select": {"id": True, "name": True, "displayName": True, "email": True}}
COMMENT = {"id": True, "body": True, "createdAt": True, "author": {"select": {"name": True}}}

MORE = {"description": True, "relations": {"offset": 0, "limit": PAGE, "select": {**fc_linearedits.RELATED, "issue": {"select": {"id": True, "identifier": True}}}}}  # what it keeps once asked for
_list, _one = {"offset": 0, "limit": PAGE}, {"select": {"id": True}}
_row = {"id": True, "labels": LISTED_LABELS, "parentIssue": _one, "team": {"select": {"id": True, "issueStates": {"offset": 0, "limit": fc_linearteams.STATES, "select": {"id": True}}}},
        "comments": {**_list, "select": {**COMMENT, "replies": {"select": COMMENT}}}}
_view = lambda view, mode, by, way, row=_row: {"view": view, "archiveMode": mode, "orderBy": by, "orderDirection": way, **{"limit": PAGE, "skip": 0}, "select": row}
expect("RetrieveEntities", *({"entities": [{"type": "Issue", "id": id}], "selectByType": {"Issue": _row}} for id in (ID, "ENG-1")),
       {"entities": [{"type": "Issue", "id": ID}], "selectByType": {"Issue": {"id": True, "subIssues": {"offset": PAGE, "limit": PAGE, "select": {"id": True}}}}})
expect("ListIssues", _view({"type": "Project", "projectId": ID}, "all", "createdAt", "ASC", {**_row, **MORE}), _view({"type": "All"}, "active", "createdAt", "ASC"), _view({"type": "User", "userId": ID, "facet": "assigned"}, "active", "createdAt", "ASC"),
       _view({"type": "Project", "projectId": ID}, "all", "createdAt", "ASC"), _view({"type": "Project", "projectId": ID}, "all", "updatedAt", "DESC"))

def _with(row, *names):
    """`row`, when it holds all of `names`."""
    if not isinstance(row, dict) or any(name not in row for name in names):
        raise Changed
    return row

def _part(*names):
    """The reader of a thing inside a row, of which only `names` are used, or None for none."""
    return lambda value, row, door: value and {name: _with(value, *names)[name] for name in names}

def _state(value, row, door):
    if not isinstance(_with(row, "status", "statusType")["status"], str):
        raise Changed
    return {"name": row["status"], "type": fc_linearteams.state_type(row["statusType"], row, door)}

def _raw(value, row, door):
    # To confirm with the real server, first in the proof: that a long text comes whole, since a text is asked for in its "default presentation"
    if value is not None and not isinstance(value, str):
        raise Changed
    return value

def _description(value, row, door):
    return fc_lineartags.shown(door, _raw(value, row, door))[0]

def _given_out(issue, door):
    """A ticket that a question asks for itself: its text, once given, is the one an edit is made from. That of a parent, a child or a blocker is not:
    it would take the place of the one that was read before."""
    return {**issue, "description": lambda arguments: fc_linearedits.given(door, "Issue", issue["id"]({}), issue["raw"]({}))}

def _searchable(value, row, door):
    return f"{_with(row, 'title', 'description')['title']} {row['description'] or ''}"

def _issue_labels(value, row, door):
    out = []
    for label in every(value):
        parent = _part("id", "name")(_with(label, "id", "name", "group")["group"], label, door)
        if parent and label["name"].lower().startswith(parent["name"].lower() + "/"):  # a label's name is without its group's
            raise Changed
        out.append({"id": label["id"], "name": label["name"], "parent": parent})
    return out

def _children(f):
    return {"offset": 0, "limit": PAGE, "select": {**select("Issue", nodes(f)), "archivedAt": True, "createdAt": True}}

def _newest(rows):
    """In the order the ordinary API gives a list."""
    return sorted(rows, key=lambda row: _with(row, "createdAt")["createdAt"], reverse=True)

def _alive(row):
    """Whether the ordinary API lists the issue when it is not asked for the archived ones."""
    return not row.get("trashed") and _with(row, "archivedAt")["archivedAt"] is None

def _related(f):
    other = [part for part in nodes(f) if part.name in ("issue", "relatedIssue")]
    return {"offset": 0, "limit": PAGE, "select": {**fc_linearedits.RELATED, "issue": {"select": select("Issue", [x for part in other for x in part.tree])}}}

def _relations(connection):
    """`relations` holds those in which this issue is the `issue`, `inverseRelations` the rest."""
    here, there = ("issue", "relatedIssue") if connection == "relations" else ("relatedIssue", "issue")
    def read(value, row, door):
        out = []
        for r in every(value):
            type, its = fc_linearedits.relation(_with(r, *fc_linearedits.RELATED, "issue"))
            if its == (connection == "relations"):
                ids = {here: row["id"], there: _with(r["issue"], "id")["id"]}
                out.append({"id": fc_linearedits.relation_id(type, **ids), "type": type, here: thing("Issue", row, door), there: thing("Issue", r["issue"], door)})
        return out
    return "relations", _related, read

def _comments(value, row, door):
    """An issue's comments and the replies to them, which the ordinary API gives in one list."""
    out = []
    for c in every(value):
        for one in (c, *every(_with(c, "replies")["replies"])):
            _with(one, *COMMENT)
            out.append({"id": one["id"], "body": fc_lineartags.shown(door, one["body"])[0], "createdAt": one["createdAt"], "user": _part("name")(one["author"], one, door)})
    return _newest(out)

def _project_in(value, row, door):
    """The project of an issue. Its documents are a list, and then each read by itself, so that a text is whole; no edit starts from them."""
    names = ("title", "body", "url", "createdAt", "updatedAt")
    def documents(arguments):
        ids = [_with(d, "id")["id"] for d in door.pages("ListDocuments", {"parent": {"type": "Project", "id": value["id"]}, "select": {"id": True}})]
        found = [_with(d, *names) for d in door.entities("Document", ids, {"id": True, **{name: True for name in names}}) if d and not d.get("trashed")]
        fc_lineartags.prepare(door, [d["body"] for d in found])
        return [{**{name: d[name] for name in names if name != "body"}, "content": fc_lineartags.shown(door, d["body"])[0]} for d in _newest(found)]
    return value and {**_part("id", "name")(value, row, door), "documents": documents}

ATTACHMENT = ("id", "title", "sourceType", "url")
FIELDS["Issue"] = {
    **{name: (name, True, plain) for name in ("id", "identifier", "title", "url", "createdAt", "updatedAt", "archivedAt")},
    "description": ("description", True, _description), "raw": ("description", True, _raw),  # the second for compose's own use: with Linear's tags
    "searchableContent": (None, lambda f: {"title": True, "description": True}, _searchable),
    "state": (None, lambda f: {"status": True, "statusType": True}, _state),
    "labels": ("labels", LISTED_LABELS, _issue_labels),
    "parent": ("parentIssue", lambda f: {"select": select("Issue", f.tree)}, lambda value, row, door: thing("Issue", value, door)),
    "children": ("subIssues", _children, lambda value, row, door: [thing("Issue", child, door) for child in _newest(every(value)) if _alive(child)]),
    "relations": _relations("relations"), "inverseRelations": _relations("inverseRelations"),
    "project": ("project", {"select": {"id": True, "name": True}}, _project_in),
    "team": ("team", lambda f: {"select": select("Team", f.tree)}, lambda value, row, door: thing("Team", _with(value, "id"), door)),
    "projectMilestone": ("projectMilestone", {"select": {"id": True, "name": True}}, _part("id", "name")),
    "assignee": ("assignee", PERSON, _part(*PERSON["select"])),
    "comments": ("comments", {"offset": 0, "limit": PAGE, "select": {**COMMENT, "replies": {"select": COMMENT}}}, _comments),
    "attachments": ("attachments", {"offset": 0, "limit": PAGE, "select": {name: True for name in ATTACHMENT}},
                    lambda value, row, door: [_part(*ATTACHMENT)(a, row, door) for a in every(value)])}

def _read(door, ids, selection):
    """The rows of the issues `ids`, None for one Linear does not have, each list inside them whole. Every text of a ticket that is given out
    comes from here, so that two reads of the same text are equal."""
    return _finished(door, door.entities("Issue", ids, selection), selection)

def _finished(door, found, selection):
    for row in found:
        if row:
            _complete(door, row, selection)
            fc_lineartags.learn(door, row)
    fc_lineartags.prepare(door, _texts(found))
    return found

def _texts(value):
    """Every text of tickets and comments in `value`, however deep, so that what they name is asked for together."""
    if isinstance(value, list):
        return [text for v in value for text in _texts(v)]
    return [text for name, v in value.items() for text in ([v] if name in ("description", "body") else _texts(v))] if isinstance(value, dict) else []

def _complete(door, row, selection):
    """Read what is left of each list that `row`, and what is in it, holds only a window of."""
    for name, how in selection.items():
        inside = how.get("select") if isinstance(how, dict) else None
        if not inside or name == "team":  # its states come whole, or are refused (fc_linearteams)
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
        """(how many things the list has, whether more follow this window)."""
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
        ids = {(x.get("relationType"), x.get("direction"), _with(x["issue"] if "issue" in x else x, "id")["id"]) for x in found}
        if not more and len(ids) == len(found) == total:
            return found
    raise RuntimeError("What was asked for kept changing in Linear while it was read, so it was not read whole. Try again in a moment.")

@root("issue")
def _issue(door, field):
    [row] = _read(door, [field.arguments["id"]], select("Issue", field.tree))
    if not row:
        raise RuntimeError("Entity not found: Issue")  # the ordinary API's own words, which callers compare
    return _given_out(thing("Issue", row, door), door)

# ----- lists of issues
FACTS = select("Issue", [fc_lineargql.Field(name, {}, (fc_lineargql.Field("identifier", {}, ()),) if name == "parent" else ()) for name in (
    "id", "identifier", "title", "url", "state", "labels", "parent", "project", "createdAt", "updatedAt", "archivedAt")])  # what a list is chosen by, and the store keeps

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
        value = field_of(issue, "raw" if f.name == "description" else f.name, {})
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
        people = [p["id"] for p in fc_linearteams.everybody(door) if fc_lineargql.passes(p, who)] if who else []
    return [{"type": "User", "userId": id, "facet": "assigned"} for id in people] or [{"type": "All"}]  # nobody active: the list of people lacks who left

@root("issues")
def _issues(door, field):
    if extra := set(field.arguments) - {"filter", "first", "after", "includeArchived"}:
        raise Unknown(min(extra))
    filter, archived = field.arguments.get("filter") or {}, field.arguments.get("includeArchived")
    asked, looked_at = select("Issue", nodes(field)), select("Issue", _fields_of(filter))
    whole = merged(merged(asked, looked_at), {name: True for name in ("identifier", "archivedAt", "createdAt")})

    def passing(rows, by=filter):
        fields, rows = _fields_of(by), list(rows)
        for row in rows:
            fc_lineartags.learn(door, row)
        if "description" in asked:
            fc_lineartags.prepare(door, _texts(rows))
        found = [thing("Issue", row, door) for row in _newest(row for row in rows if row) if _alive(row) or archived and not row.get("trashed")]
        return [_given_out(t, door) for t in found if fc_lineargql.passes(_facts(door, t, fields), by)]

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
    selection, size = merged(whole, {"project": FACTS["project"]}), len(store.rows)
    if len(ids) / fc_lineardoor.BATCH > (size / (PAGE - 1) + 1 if size > PAGE else 1):  # a list gives five times as many in a call, and what is in them is the same
        by = {row["id"]: row for row in door.pages("ListIssues", {"view": {"type": "Project", "projectId": project}, "archiveMode": "all", "orderBy": "createdAt", "orderDirection": "ASC", "select": selection})}
        rows = _finished(door, [by[id] for id in ids if id in by], selection)
        left = [id for id in ids if id not in by]  # the list says nothing of why
        by = {**{row["id"]: row for row in rows}, **dict(zip(left, _read(door, left, selection)))}
        rows = [by[id] for id in ids]
    else:
        rows = _read(door, ids, selection)
    store.gone([id for id, row in zip(ids, rows) if not _in(project, row)])
    return passing(rows)

def _in(project, row):
    return row and not row.get("trashed") and (_with(row, "project")["project"] or {}).get("id") == project

def _store(door, project, whole):
    if not fc_linearstore.UUID.fullmatch(str(project)):
        raise Unknown(project)
    def timed(row):
        try:
            fc_linearstore.when(_with(row, *FACTS)["updatedAt"])  # a full time with its zone, by which changes are found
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
