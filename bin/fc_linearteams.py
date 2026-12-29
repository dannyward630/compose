"""Teams, their states and labels, people, files and who is signed in, for a workspace that is signed in in the browser (fc_linearagent)."""
import functools, re, time
import fc_lineardoor, fc_lineargql, fc_linearwait

Unknown, Changed, FIELDS, PAGE = fc_lineardoor.Unknown, fc_lineardoor.Changed, fc_lineardoor.FIELDS, fc_lineardoor.PAGE
expect, ID, TEXT = fc_lineardoor.expect, fc_lineardoor.ID, fc_lineardoor.TEXT
root, select, thing, plain, rows, nodes, whole = (
    fc_lineardoor.root, fc_lineardoor.select, fc_lineardoor.thing, fc_lineardoor.plain, fc_lineardoor.rows, fc_lineardoor.nodes, fc_lineardoor.whole)

USERS_PAGE = 250
STATES = 250  # the most states of a team, far more than one has: more is Changed
LABEL = {"id": True, "name": True, "isGroup": True, "groupType": True, "parent": {"select": {"id": True, "name": True}}}

_page, _team_row = {"limit": PAGE, "skip": 0}, {"id": True, "issueStates": {"offset": 0, "limit": STATES, "select": {"id": True}}}
expect("GetCurrentUser", {"select": {"id": True}})
expect("RetrieveEntities", {"entities": [{"type": "Team", "id": ID}], "selectByType": {"Team": _team_row}})
expect("ListTeams", {**_page, "select": _team_row})
expect("ListUsers", {"orderBy": "createdAt", "limit": USERS_PAGE, "skip": 0, "select": {"id": True}},
       {"team": {"id": ID}, "query": TEXT, "limit": USERS_PAGE, "skip": 0, "select": {"id": True}})
expect("ListIssueLabels", {"view": {"type": "Team", "team": {"id": ID}}, "includeGroups": True, "orderBy": "createdAt", **_page, "select": LABEL},
       {"view": {"type": "Team", "team": {"id": ID}, "includeWorkspaceLabels": False, "includeInheritedLabels": False}, "name": TEXT, "includeGroups": True, "orderBy": "createdAt", **_page, "select": LABEL})
expect("CreateIssueLabel", {"name": TEXT, "team": {"id": ID}}, {"name": TEXT, "team": {"id": ID}, "parent": {"id": ID}})
expect("ReadFile", {"assetUrl": "https://uploads.linear.app/a/b"})


class NoState(RuntimeError):
    """No tool makes a workflow state, so a person does. `told` is the file that says they read it (fc_planstate.linear_planning)."""
    def __init__(self, message, told):
        super().__init__(message)
        self.told = told


def _unfiltered(things, arguments):
    """A list nothing asks with a filter: one given would otherwise be passed over."""
    if "filter" in arguments:
        raise Unknown("filter")
    return things

def state_type(value, row, door):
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
FIELDS["WorkflowState"] = {"id": ("id", True, plain), "name": ("name", True, plain), "type": ("stateType", True, state_type), "position": ("position", True, plain)}
FIELDS["User"] = {name: (name, True, plain) for name in ("id", "name", "displayName", "email")}
FIELDS["Team"] = {
    **{name: (name, True, plain) for name in ("id", "key", "name")},
    "states": ("issueStates", lambda f: {"offset": 0, "limit": STATES, "select": select("WorkflowState", nodes(f))}, lambda value, row, door: functools.partial(
        _unfiltered, [thing("WorkflowState", s, door) for s in whole(value)])),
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
    return _all_teams(door, nodes(_unfiltered(field, field.arguments)))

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

def everybody(door):
    found = _people(door, {"orderBy": "createdAt", "select": {name: True for name in FIELDS["User"]}})
    if any(name not in row for row in found for name in FIELDS["User"]):
        raise Changed
    return [{name: row[name] for name in FIELDS["User"]} for row in found]

@root("users")
def _users(door, field):
    return [u for u in everybody(door) if fc_lineargql.passes(u, field.arguments.get("filter"))]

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
            "teams": lambda arguments: _unfiltered(_teams_of(door, me, nodes(asked["teams"])), arguments)}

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
    door = fc_lineardoor.Door(path, holder, time.monotonic() + fc_linearwait.CALL_SECONDS)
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
