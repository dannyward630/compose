"""Linear for a workspace that is signed in in the browser: compose's own GraphQL questions, answered with the tools of Linear's server for
agents, in the shape they ask for. This is the ONE module that knows a tool's name, its inputs and how its answer is read: after a change
by Linear, only this file and tests/linear_agent change. Nothing on a pasted key's way imports it (fc_linearapi.linear_gql does, once it
holds a sign-in).

A *thing* is a dict under GraphQL's names. A value may be a function of the field's arguments, called only when it is asked for.
ROOTS holds the resolver of each root field, FIELDS how each field of a kind is selected from a tool and read from its row."""
import re, time
import fc_linearmcp, fc_lineargql

Unknown, Refused = fc_lineargql.Unknown, fc_linearmcp.Refused
PAGE = 50    # the most rows a listing tool gives at once
BATCH = 10   # the most things RetrieveEntities takes at once
CHANGED = "Linear changed how its tools work, and this compose is older than that change. Update compose, or use a key meanwhile."

ROOTS = {}     # (operation, root field) -> resolver(door, field): the thing, the whole list of a connection, or None
FIELDS = {}    # kind, as RetrieveEntities names it -> {GraphQL name: (the tool's name, True or the nested selection, read(value, row, door))}
MAYBE = {}     # kind -> the tool's names of what may be empty, and which Linear may then leave out (to confirm with the real server)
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
        list moved in between, so a row may have been skipped, and it is read again from the start. A list of several pages ends with a look at
        the first one again: a row that is there now and was not read came from a page still to be read, while another one's end kept the pages in step."""
        first = {**arguments, "limit": most, "skip": 0}
        for _ in range(3):
            out = []
            while True:
                answer = self.read(tool, {**arguments, "limit": most, "skip": max(0, len(out) - 1)})
                found, page = rows(answer), answer.get("page")
                if not isinstance(page, dict) or not isinstance(page.get("hasMore"), bool) or not all(row.get("id") for row in found):  # to confirm with the real server
                    raise Changed
                if out and (not found or found[0]["id"] != out[-1]["id"]):
                    break
                out += found[1:] if out else found
                if not page["hasMore"]:
                    if len(out) <= most or {row.get("id") for row in rows(self.read(tool, first))} <= {row["id"] for row in out}:
                        return out
                    break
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
    """Whether a refusal says that a thing is not there, and not a field or a tool. To confirm with the real server."""
    return not refused.suspect and ("not found" in refused.text.lower() or "does not exist" in refused.text.lower())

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
    """The row of a tool as a thing of `kind`: each field is read when it is asked for, and one that was selected and is not there is Changed,
    or None when it may be empty (MAYBE)."""
    def value(name, how, read):
        def get(arguments):
            if name and name not in row and name not in MAYBE.get(kind, ()):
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


# ---------- group: writing tickets and relations ----------


# ---------- group: comments, projects, milestones, documents ----------
for _tool, _inputs in {
        "RetrieveEntities": ["entities.type", "entities.id", "selectByType"],
        "ListProjects": ["view.type", "orderBy", "limit", "skip", "select"],
        "ListDocuments": ["parent.type", "parent.id", "limit", "skip", "select"],
        "ListIssues": ["view.type", "view.projectId", "archiveMode", "orderBy", "orderDirection", "limit", "select"],
        "CreateDocument": ["title", "content", "parent.type", "parent.id"],
        "UpdateDocument": ["document.id", "title", "content.type", "content.value"],
        "UpdateProject": ["project.id", "content.type", "content.value"]}.items():
    EXPECTED[_tool] = sorted({*EXPECTED.get(_tool, ()), *_inputs})  # another group may use the same tool

UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
SEEN_SECONDS = 60  # how long the titles a search read serve the next one: `ground` asks for ten terms in a row
_slugs = {}   # (workspace, a project's slug) -> its id, neither of which ever changes
_titles = {}  # workspace -> (when, every document the person can see, without its text)

# ----- the safe edit; the frame's section gets these two from the writing group, and then they go from here
_given = {}  # (kind, id) -> the text this process was last given

def gave(kind, id, text):
    _given[kind, id] = text or ""

def check(door, kind, id):
    """Read the text again right before it is written over. RuntimeError when it is not the one this process was last given, or it was given none.
    It compares with the last text given, not with the one an edit was built from: whoever reads twice builds from the second."""
    if (_text(door, kind, id) or "") != _given.get((kind, id)):
        raise RuntimeError(f"The {kind.lower()} changed meanwhile, so nothing was written. Read it again and repeat the edit.")

def _text(door, kind, id):
    return _there(door, kind, id, {"id": True, "content": True}).get("content")  # to confirm with the real server: that two reads are equal
# -----

def _nodes(connection):
    """What is selected of each thing of a connection."""
    return next((part.tree for part in connection.tree if part.name == "nodes"), ())

def _gone(kind):
    return RuntimeError(f"Entity not found: {kind}")

def _there(door, kind, id, selection):
    """The row of a project or a document, by its id, slug or address: always from this one tool where a text is asked for, so that two reads are equal."""
    row = door.entities(kind, [id], selection)[0]
    if not row or row.get("trashed"):
        raise _gone(kind)
    return row

def _content(kind):
    def read(value, row, door):
        gave(kind, row["id"], value)
        return value
    return "content", True, read  # to confirm with the real server: that content comes whole

# To confirm with the real server, all down to FIELDS["Document"]: the names and forms of these fields, in a list and alone.
def _some_of(name, kind):
    """The first 50 of a list inside a row, as the ordinary API gives without `first`."""
    def read(value, row, door):
        found = items(value)
        if len(found) < PAGE and isinstance(value, dict) and (value.get("page") or {}).get("hasMore"):
            raise Changed
        return [thing(kind, x, door) for x in found]
    return name, lambda f: {"offset": 0, "limit": PAGE, "select": select(kind, _nodes(f))}, read

def _date(value, row, door):
    value = value.get("date") if isinstance(value, dict) and "date" in value else value
    if value is not None and not isinstance(value, str):
        raise Changed
    return value

def _status(value, row, door):
    if not isinstance(value, str):
        raise Changed
    return {"name": value}

def _lead(value, row, door):
    if value is not None and not (isinstance(value, dict) and value.get("name")):
        raise Changed
    return value

PARENTS = ("Project", "Initiative", "Team", "Issue", "Release", "Cycle")  # what a document can be in, by ListDocuments' parent.type

def _parent(value, row, door):
    """The project a document is in, None for one that is in something else."""
    if value is None:
        return None
    kind = isinstance(value, dict) and (value.get("entityName") or value.get("type"))
    if kind not in PARENTS or kind == "Project" and not (value.get("id") and value.get("name")):
        raise Changed
    return {"id": value["id"], "name": value["name"]} if kind == "Project" else None

FIELDS.setdefault("Team", {name: (name, True, plain) for name in ("id", "name", "key")})
FIELDS["ProjectMilestone"] = {"id": ("id", True, plain), "name": ("name", True, plain), "targetDate": ("targetDate", True, _date)}
FIELDS["Project"] = {
    **{name: (name, True, plain) for name in ("id", "name", "slugId", "url", "description")}, "content": _content("Project"), "targetDate": ("targetDate", True, _date),
    "status": ("status", True, _status), "lead": ("lead", {"select": {"id": True, "name": True}}, _lead),
    "teams": _some_of("teams", "Team"), "projectMilestones": _some_of("milestones", "ProjectMilestone")}
FIELDS["Document"] = {**{name: (name, True, plain) for name in ("id", "title", "url", "createdAt", "updatedAt")}, "content": _content("Document"), "project": ("parent", True, _parent)}

MAYBE.update(Project=("content", "description", "targetDate", "lead"), Document=("content", "parent"), ProjectMilestone=("targetDate",))

def _only(arguments, *known):
    for name in arguments:
        if name not in known:
            raise Unknown(name)

def _own(tree):
    """What a project's own row answers: its documents and its issues are lists of other tools."""
    return [f for f in tree if f.name not in ("documents", "issues")]

def project_thing(door, row, tree):
    """The project of `row`, which was selected with _own(tree), with the lists `tree` asks for: each is read only when it is asked for."""
    out = thing("Project", row, door)
    for f in tree:
        if f.name == "documents":
            out["documents"] = lambda a, f=f: _documents(door, row["id"], a, _nodes(f))
        elif f.name == "issues":
            out["issues"] = lambda a, f=f: _newest(door, row["id"], a, f)
    return out

def _documents(door, project, arguments, tree):
    """Every document of the project with the id `project`, the newest first and always in one order; the texts ten in a call. For the question
    whether anything changed, which sees 50, the newest is the one changed last."""
    _only(arguments, "first", "after")
    by = "updatedAt" if {f.name for f in tree} == {"id", "updatedAt"} else "createdAt"
    listed = select("Document", [f for f in tree if f.name not in ("content", "project")])
    try:
        found = door.pages("ListDocuments", {"parent": {"type": "Project", "id": project}, "select": {**listed, by: True}})
    except Refused as e:
        raise _gone("Project") if missing(e) else e
    if not found:
        _there(door, "Project", project, {"id": True})  # a project that is gone is not one without documents
    if any(not isinstance(row.get(by), str) for row in found):
        raise Changed
    found.sort(key=lambda row: (row[by], row["id"]), reverse=True)
    return [{**d, "project": {"id": project}} for d in _with_texts(door, found, tree)]

def _with_texts(door, found, tree):
    if any(f.name == "content" for f in tree):
        texts = door.entities("Document", [row["id"] for row in found], {"id": True, "content": True})
        found = [{**row, "content": text.get("content")} for row, text in zip(found, texts) if text and not text.get("trashed")]  # one deleted since is gone
    return [thing("Document", row, door) for row in found]

def _newest(door, project, arguments, field):
    """The issue that changed last, for the question whether anything did. Everything else about a project's issues is asked of `issues`."""
    if arguments != {"first": 1, "orderBy": "updatedAt", "includeArchived": True} or [f.name for f in field.tree] != ["nodes"] or {f.name for f in _nodes(field)} != {"id", "updatedAt"}:
        raise Unknown("issues")
    found = rows(door.read("ListIssues", {"view": {"type": "Project", "projectId": project}, "archiveMode": "all", "orderBy": "updatedAt", "orderDirection": "DESC",
                                          "limit": 2, "select": {"id": True, "updatedAt": True}}))
    when = [row.get("updatedAt") for row in found]
    if not all(isinstance(w, str) for w in when) or when != sorted(when, reverse=True):  # two, to see that the newest does come first
        raise Changed
    return found[:1]

@root("project")
def _project(door, field):
    _only(field.arguments, "id")
    id, own = field.arguments["id"], _own(field.tree)
    row = {"id": id} if not own and UUID.fullmatch(id) else _there(door, "Project", id, select("Project", own))
    return project_thing(door, row, field.tree)

@root("projects")
def _projects(door, field):
    """By an id or a slug one call, by a name all that the person can see, 50 in a call."""
    _only(field.arguments, "filter", "first", "after")
    wanted, tree, found = field.arguments.get("filter"), _nodes(field), []
    def passing(rows):
        if any(not isinstance(row.get(k), str) for row in rows for k in ("id", "name", "slugId")):
            raise Changed
        return [row for row in rows if fc_lineargql.passes({k: row[k] for k in ("id", "name", "slugId")}, wanted)]
    way = wanted["or"][0] if wanted and len(wanted.get("or") or ()) == 1 else wanted or {}
    name, want = next(iter(way.items())) if len(way) == 1 else (None, None)
    one = name in ("id", "slugId") and isinstance(want, dict) and set(want) == {"eq"}
    if one:
        known = _slugs.get((door.holder, want["eq"]))
        if known and not _own(tree):
            return [project_thing(door, {"id": known}, tree)]
        found = passing([row for row in door.entities("Project", [want["eq"]], {**select("Project", _own(tree)), "name": True, "slugId": True}) if row and not row.get("trashed")])
    if not found and not (one and name == "id"):  # also for a slug that was not found: to confirm with the real server, that it takes one
        listed = select("Project", [f for f in _own(tree) if f.name != "content"])
        found = passing(door.pages("ListProjects", {"view": {"type": "All"}, "orderBy": "createdAt", "select": {**listed, "name": True, "slugId": True}}))
        if any(f.name == "content" for f in tree):
            found = [{**row, "content": _text(door, "Project", row["id"])} for row in found]
    _slugs.update({(door.holder, row["slugId"]): row["id"] for row in found})
    return [project_thing(door, row, tree) for row in found]

def _document_thing(door, id, tree):
    return thing("Document", _there(door, "Document", id, select("Document", tree)), door)

@root("document")
def _document(door, field):
    _only(field.arguments, "id")
    return _document_thing(door, field.arguments["id"], field.tree)

@root("searchDocuments")
def _search(door, field):
    """The documents whose title holds the term, from the titles of all the person can see: the tool that searches goes by meaning, and gives no
    sign of what it left out. Words that are only in a text are not found, which `doc search` says."""
    _only(field.arguments, "term", "first")
    _only([f.name for f in field.tree], "nodes")
    when, found = _titles.get(door.holder, (0, None))
    if found is None or time.monotonic() - when > SEEN_SECONDS:
        found = door.pages("ListDocuments", {"select": {name: True for name in ("id", "title", "url", "createdAt", "updatedAt", "parent")}})
        if any(not isinstance(row.get("title"), str) for row in found):
            raise Changed
        _titles[door.holder] = time.monotonic(), found
    found = [row for row in found if field.arguments["term"].lower() in row["title"].lower()]
    return _with_texts(door, found[:field.arguments.get("first", PAGE)], _nodes(field))

def _written(door, kind, tool, arguments):
    """The tool's answer. To confirm with the real server: that one which is no refusal means that the change was made."""
    try:
        answer = door.write(tool, arguments)
    except Refused as e:
        raise _gone(kind) if missing(e) else e
    if answer.get("success") is False:
        raise RuntimeError(f"Linear did not change the {kind.lower()}.")
    return answer

def _update(door, field, kind, tool, known):
    _only(field.arguments, "id", "input")
    id, given = field.arguments["id"], dict(field.arguments["input"])
    _only(given, *known)
    if not given or not all(isinstance(v, str) for v in given.values()):
        raise Unknown("input")
    if "content" in given:
        given["content"] = [{"type": "replace", "value": given["content"]}]
        check(door, kind, id)
    _written(door, kind, tool, {kind.lower(): {"id": id}, **given})
    return {"success": True}

@root("projectUpdate", "mutation")
def _project_update(door, field):
    return _update(door, field, "Project", "UpdateProject", ("content",))

@root("documentUpdate", "mutation")
def _document_update(door, field):
    return _update(door, field, "Document", "UpdateDocument", ("title", "content"))

@root("documentCreate", "mutation")
def _document_create(door, field):
    _only(field.arguments, "input")
    given = field.arguments["input"]
    _only(given, "title", "content", "projectId")
    if len(given) != 3 or not all(isinstance(v, str) for v in given.values()):
        raise Unknown("input")
    answer = _written(door, "Project", "CreateDocument", {"title": given["title"], "content": given["content"], "parent": {"type": "Project", "id": given["projectId"]}})
    _titles.pop(door.holder, None)
    asked = next((f.tree for f in field.tree if f.name == "document"), ())
    if not asked:
        return {"success": True}
    try:
        made = answer.get("document", answer)  # to confirm with the real server: where the answer holds the new document's id
        if not isinstance(made, dict) or not isinstance(made.get("id"), str):
            raise Changed
        document = _document_thing(door, made["id"], asked)
        return {"success": True, "document": {f.name: _field(document, f.name, f.arguments) for f in asked}}
    except (RuntimeError, OSError) as e:  # an OSError, as for every write that may have gone through: it is not to be sent again
        raise OSError(f"The document \"{given['title']}\" was created in Linear, but it could not be read back: {str(e).rstrip('.')}. "
                      "Look for it in the project before creating it again.") from e
