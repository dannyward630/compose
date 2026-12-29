"""Linear for a workspace that is signed in in the browser: compose's own GraphQL questions, answered with the tools of Linear's server for
agents, in the shape they ask for. This is the ONE module that knows a tool's name, its inputs and how its answer is read: after a change
by Linear, only this file and tests/linear_agent change. Nothing on a pasted key's way imports it (fc_linearapi.linear_gql does, once it
holds a sign-in).

A *thing* is a dict under GraphQL's names. A value may be a function of the field's arguments, called only when it is asked for.
ROOTS holds the resolver of each root field, FIELDS how each field of a kind is selected from a tool and read from its row."""
import functools, re, time
import fc_linearmcp, fc_linearwait, fc_lineargql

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

    def read(self, tool, arguments, **how):
        return self._call(tool, arguments, False, **how)

    def write(self, tool, arguments):
        """As `read`, for a tool that changes something: an OSError when it may have gone through."""
        return self._call(tool, arguments, True)

    def _call(self, tool, arguments, write, **how):
        try:
            return fc_linearmcp.call(self.path, self.holder, tool, arguments, write, self.deadline, **how)
        except Refused as e:
            if e.suspect and altered(fc_linearmcp.tools(self.path, self.holder), [tool]):
                raise Changed from None
            raise

    def pages(self, tool, arguments, most=PAGE):
        """Every row a listing tool has, from all its pages."""
        out = []
        while True:
            answer = self.read(tool, {**arguments, "limit": most, "skip": len(out)})
            found = rows(answer)
            out += found
            if not found or not (answer.get("page") or {}).get("hasMore"):
                return out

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
EXPECTED["RetrieveEntities"] = ["entities.type", "entities.id", "selectByType"]
EXPECTED["ListTeams"] = ["limit", "skip", "select"]
EXPECTED["ListUsers"] = ["team.id", "query", "orderBy", "limit", "skip", "select"]
EXPECTED["ListIssueLabels"] = ["view.type", "view.team.id", "view.includeWorkspaceLabels", "view.includeInheritedLabels", "name", "includeGroups", "orderBy", "limit", "skip", "select"]
EXPECTED["CreateIssueLabel"] = ["name", "team.id", "parent.id"]
EXPECTED["ReadFile"] = ["assetUrl"]

USERS_PAGE = 250
STATES = 250  # the most states of a team, far more than one has: more is Changed
LABEL = {"id": True, "name": True, "isGroup": True, "groupType": True, "parent": {"select": {"id": True, "name": True}}}


class NoState(RuntimeError):
    """No tool makes a workflow state, so a person does. `told` is the file that says they read it (fc_planstate.linear_planning)."""
    def __init__(self, message, told):
        super().__init__(message)
        self.told = told


def _nodes(connection):
    """What is selected of each thing of a connection."""
    return next((part.tree for part in connection.tree if part.name == "nodes"), ())

def _whole(value):
    """The things of a list inside a row, when the row holds all of them."""
    if isinstance(value, dict) and (value.get("page") or {}).get("hasMore") is not False:
        raise Changed
    return items(value)

def _unfiltered(things, arguments):
    """A list nothing asks with a filter: one given would otherwise be passed over."""
    if "filter" in arguments:
        raise Unknown("filter")
    return things

def _state_type(value, row, door):
    # to confirm with the real server: a state's type is `stateType`, since `type` names the kind of an entity
    if value not in ("triage", "backlog", "unstarted", "started", "completed", "canceled", "duplicate"):
        raise Changed
    return "canceled" if value == "duplicate" else value  # as the ordinary API gives it, and fc_tasks.state_name reads it

def _label(row):
    # to confirm with the real server: the fields of a label, and that a group always says its type
    try:
        parent = row["parent"] and {"id": row["parent"]["id"], "name": row["parent"]["name"]}
        label = {**{k: row[k] for k in ("id", "name", "isGroup", "groupType")}, "parent": parent}
        if type(label["isGroup"]) is not bool or label["groupType"] not in (("singleSelect", "multiSelect") if label["isGroup"] else (None, "singleSelect", "multiSelect")) \
                or not isinstance(label["name"], str) or parent and not isinstance(parent["name"], str):
            raise Changed
    except (KeyError, TypeError, AttributeError):
        raise Changed from None
    return label

def _prefixed(labels):
    """Whether Linear shows grouped labels with their group's name in front: all of them, and at least three, with one separator. A single
    `Bug: UI` in the group `Bug` is a name a person gave. To confirm with the real server: it does not."""
    seps = [re.match(re.escape(l["parent"]["name"]) + r"(\s*[/\\>:|\u2192\u203a\u00bb\u00b7\u2022]|\s+[-\u2013\u2014]\s)", l["name"], re.I) for l in labels if l["parent"]]
    return len(seps) >= 3 and all(seps) and len({m[1] for m in seps}) == 1

def _labels_of(door, team, **more):
    """The labels a team's issues can carry, the newest first as the ordinary API gives them: of two with one name compose takes the first."""
    view = {"type": "Team", "team": {"id": team}, **({"includeWorkspaceLabels": False, "includeInheritedLabels": False} if "name" in more else {})}
    labels = [_label(row) for row in door.pages("ListIssueLabels", {"view": view, "includeGroups": True, "orderBy": "createdAt", "select": LABEL, **more})]
    if _prefixed(labels):
        raise Changed
    return labels

def _team_labels(value, row, door):
    def of(arguments):
        kept = door.__dict__.setdefault("team_labels", {})  # one question may ask the same team for many issues
        if row["id"] not in kept:
            kept[row["id"]] = _labels_of(door, row["id"])
        return [label for label in kept[row["id"]] if fc_lineargql.passes(label, arguments.get("filter"))]
    return of

# to confirm with the real server: a team's states come as `issueStates`, and the rows of teams, states and people use these names
FIELDS["WorkflowState"] = {"id": ("id", True, plain), "name": ("name", True, plain), "type": ("stateType", True, _state_type), "position": ("position", True, plain)}
FIELDS["User"] = {name: (name, True, plain) for name in ("id", "name", "displayName", "email")}
FIELDS["Team"] = {
    **{name: (name, True, plain) for name in ("id", "key", "name")},
    "states": ("issueStates", lambda f: {"offset": 0, "limit": STATES, "select": select("WorkflowState", _nodes(f))}, lambda value, row, door: functools.partial(
        _unfiltered, [thing("WorkflowState", s, door) for s in _whole(value)])),
    "labels": (None, True, _team_labels)}

@root("team")
def _team(door, field):
    row = door.entities("Team", [field.arguments["id"]], select("Team", field.tree))[0]
    if not row:
        raise RuntimeError("Entity not found: Team")
    return thing("Team", row, door)

def _all_teams(door, tree):
    return [thing("Team", row, door) for row in door.pages("ListTeams", {"select": select("Team", tree)})]

@root("teams")
def _teams(door, field):
    return _all_teams(door, _nodes(_unfiltered(field, field.arguments)))

def _people(door, arguments):
    """Every person ListUsers has. Its next page begins where the page says, not after the rows that came."""
    out, skip = [], 0
    while True:
        answer = door.read("ListUsers", {**arguments, "limit": USERS_PAGE, "skip": skip})
        out += rows(answer)
        page = answer.get("page")
        if not isinstance(page, dict) or type(page.get("hasMore")) is not bool:
            raise Changed
        if not page["hasMore"]:
            return out
        if type(page.get("nextOffset")) is not int or page["nextOffset"] <= skip:
            raise Changed
        skip = page["nextOffset"]

@root("users")
def _users(door, field):
    found = _people(door, {"orderBy": "createdAt", "select": {name: True for name in FIELDS["User"]}})
    if any(name not in row for row in found for name in FIELDS["User"]):
        raise Changed
    return [u for u in ({name: row[name] for name in FIELDS["User"]} for row in found) if fc_lineargql.passes(u, field.arguments.get("filter"))]

def _teams_of(door, me, tree):
    """The teams `me` is a member of: ListTeams gives all they can see, so each team is asked whether they are in it."""
    return [team for team in _all_teams(door, tree)
            if any(u.get("id") == me["id"] for u in _people(door, {"team": {"id": team["id"]({})}, "query": me["email"], "select": {"id": True}}))]

@root("viewer")
def _viewer(door, field):
    asked = {f.name: f for f in field.tree}
    extra = {name: True for name in ("displayName", "email") if name in asked or name == "email" and "teams" in asked}
    me = door.read("GetCurrentUser", {"select": {"id": True, "name": True, "organization": True, **extra}}).get("user")
    if not isinstance(me, dict) or not isinstance(me.get("organization"), dict) or any(name not in me for name in extra):
        raise Changed
    org = {"name": me["organization"].get("name"), "urlKey": me["organization"].get("slug")}
    if not all((me.get("id"), me.get("name"), *org.values())):
        raise Changed
    return {"id": me["id"], "name": me["name"], **{name: me[name] for name in extra}, "organization": org,
            "teams": lambda arguments: _unfiltered(_teams_of(door, me, _nodes(asked["teams"])), arguments)}

def _made(door, answer, given):
    """The label CreateIssueLabel made: from its answer when that holds it, else read back."""
    name = given["name"].lower()
    for value in (answer, *answer.values()):  # to confirm with the real server: where the answer holds the label
        if isinstance(value, dict) and isinstance(value.get("id"), str) and str(value.get("name")).lower() == name:
            return {"id": value["id"], "name": value["name"]}
    found = [l for l in _labels_of(door, given["teamId"], name=given["name"]) if l["name"].lower() == name and (l["parent"] or {}).get("id") == given.get("parentId")]
    if len(found) != 1:
        raise RuntimeError("Linear took the new label, but Compose could not read it back, so look at the team's labels in Linear before trying again.")
    return {"id": found[0]["id"], "name": found[0]["name"]}

@root("issueLabelCreate", "mutation")
def _label_create(door, field):
    given = field.arguments["input"]
    if extra := sorted(set(given) - {"name", "teamId", "parentId"}):
        raise Unknown(extra[0])
    answer = door.write("CreateIssueLabel", {"name": given["name"], "team": {"id": given["teamId"]}, **({"parent": {"id": given["parentId"]}} if given.get("parentId") else {})})
    return {"success": True, "issueLabel": lambda arguments: _made(door, answer, given)}

@root("workflowStateCreate", "mutation")
def _state_create(door, field):
    given = field.arguments["input"]
    team = door.entities("Team", [given["teamId"]], {"id": True, "name": True})[0]
    if not team:
        raise RuntimeError("Entity not found: Team")
    if "name" not in team:
        raise Changed
    raise NoState(f"Add a state named \"{given['name']}\" to the team {team['name']} in Linear's settings, and Compose will use it.",
                  door.path.parent / f"told-no-state-{given['teamId']}")

def _shown(content):
    """Whether an answer without an object is a picture, or the text of a file. A short text with a signed address in it is neither: it
    tells of another file, in words compose does not follow, since a file's own text may look the same."""
    parts = [p for p in content if isinstance(p, dict)] if isinstance(content, list) else []
    texts = [str(p.get("text")) for p in parts if p.get("type") == "text"]
    return any(p.get("type") == "image" for p in parts) or bool(texts) and not any(
        len(t.splitlines()) < 6 and re.search(r"https://\S+[?&][\w-]*signature=", t, re.I) for t in texts)

def signed_address(path, holder, url):
    """The signed address of a file uploaded to Linear, which is fetched without the sign-in. A picture or a text has none: Linear gives
    it only as something for a model to look at or read, resized or cut, so there is no exact copy to save."""
    door = Door(path, holder, time.monotonic() + fc_linearwait.CALL_SECONDS)
    try:
        signed = door.read("ReadFile", {"assetUrl": url}, structured=True).get("downloadUrl")  # to confirm with the real server: the field's name
    except RuntimeError as e:
        if not hasattr(e, "content"):
            raise
        if not _shown(e.content):
            raise Changed from None
        raise RuntimeError("Linear gives this file only inside an answer for an agent, so Compose cannot save it as it is. "
                           f"Open it in Linear: {url.split('?')[0]}") from None
    if not isinstance(signed, str) or not signed.startswith("https://"):
        raise Changed
    return signed


# ---------- group: reading tickets ----------


# ---------- group: writing tickets and relations ----------


# ---------- group: comments, projects, milestones, documents ----------
