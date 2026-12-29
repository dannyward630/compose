"""One made-up Linear workspace that both doors answer from, so that a question can be asked through each and the answers compared:
`both(test, ...)` sets it up. DATA is under GraphQL's names, a relation or a parent by id. The key's door gets its answer from DATA by
fc_lineargql itself; the door for a sign-in gets it from the tools in TOOLS, written after the real list and, once it is there, after
tests/linear_agent/shapes-*.json. Each group adds its tools and what DATA lacks in its own section."""
import copy, json, time
import fc_lineargql, linear_agent_kit

def uid(kind, n):
    return f"{kind:08x}-0000-4000-8000-{n:012x}"

USERS = [{"id": uid(1, 1), "name": "Ann Lee", "displayName": "ann", "email": "ann@example.com"}, {"id": uid(1, 2), "name": "Bo Berg", "displayName": "bo", "email": "bo@example.com"}]
ORGANIZATION = {"id": uid(2, 1), "name": "Acme", "urlKey": "acme"}
STATES = [{"id": uid(3, n), "name": name, "type": type, "position": n} for n, (name, type) in enumerate(
    (("Backlog", "backlog"), ("Todo", "unstarted"), ("In Progress", "started"), ("In Review", "started"), ("Done", "completed"), ("Canceled", "canceled"), ("Duplicate", "canceled")), 1)]
LABELS = [{"id": uid(4, 1), "name": "Type", "isGroup": True, "groupType": "singleSelect", "parent": None}, {"id": uid(4, 2), "name": "Feature", "isGroup": False, "groupType": None, "parent": uid(4, 1)},
          {"id": uid(4, 3), "name": "Story", "isGroup": False, "groupType": None, "parent": uid(4, 1)}, {"id": uid(4, 4), "name": "Task", "isGroup": False, "groupType": None, "parent": uid(4, 1)},
          {"id": uid(4, 5), "name": "Ready", "isGroup": False, "groupType": None, "parent": None}]
TEAMS = [{"id": uid(5, 1), "key": "ENG", "name": "Engineering"}]
MILESTONES = [{"id": uid(6, 1), "name": "Beta", "targetDate": "2027-02-01"}]
PROJECTS = [{"id": uid(7, 1), "name": "Shop", "slugId": "a1b2c3d4e5f6", "url": "https://linear.app/acme/project/shop-a1b2c3d4e5f6", "description": "The shop", "content": "# Shop\n\n## Repos\n\n- acme/shop\n",
             "status": "In Progress", "lead": uid(1, 1), "targetDate": "2027-03-01"}]
DOCUMENTS = [{"id": uid(8, n), "title": title, "content": f"# {title}\n\nText of {title}.\n", "url": f"https://linear.app/acme/document/doc-{n:012x}", "createdAt": "2026-12-01T08:00:00.000Z",
              "updatedAt": f"2026-12-{10 + n}T08:00:00.000Z", "project": uid(7, 1)} for n, title in enumerate(("Product delivery plan", "PRD", "Verification policies"), 1)]

def _issue(n, title, state, labels, parent=None, blocked_by=(), description="", archived=None):
    return {"id": uid(9, n), "identifier": f"ENG-{n}", "title": title, "description": description, "url": f"https://linear.app/acme/issue/ENG-{n}/ticket", "state": uid(3, state), "labels": [uid(4, l) for l in labels],
            "parent": parent and uid(9, parent), "blockedBy": [uid(9, b) for b in blocked_by], "project": uid(7, 1), "team": uid(5, 1), "projectMilestone": uid(6, 1) if n == 1 else None, "assignee": uid(1, 1) if n == 3 else None,
            "priority": 2, "attachments": [], "comments": [], "createdAt": "2026-12-01T08:00:00.000Z", "updatedAt": f"2026-12-{10 + n}T08:00:00.000Z", "archivedAt": archived}

ISSUES = [_issue(1, "Checkout", 3, [2]), _issue(2, "Pay by card", 3, [3, 5], 1, description="## Acceptance criteria\n\n- [ ] A card is taken\n"),
          _issue(3, "The form", 5, [4], 2, description="```compose\nid: T1\nfiles: src/form.py\n```\n"), _issue(4, "The receipt", 2, [4], 2, [3], "```compose\nid: T2\n```\n"),
          _issue(5, "Pay later", 2, [3], 1, [2]), _issue(6, "An old idea", 6, [3], 1), _issue(7, "Put away", 5, [3], None, archived="2026-12-20T08:00:00.000Z")]
COMMENTS = [{"id": uid(10, 1), "issue": uid(9, 3), "body": "* rerouted: red (run r1)", "createdAt": "2026-12-21T08:00:00.000Z", "user": uid(1, 2)}]

DATA = [ISSUES, COMMENTS, LABELS, PROJECTS, DOCUMENTS]  # what a change may touch
CHANGES = {}  # mutation -> what it does to DATA by its arguments, giving its answer

def put(data):
    for things, were in zip(DATA, copy.deepcopy(data)):
        things[:] = were


# ---------- what the ordinary API answers ----------
def _by(things, id):
    return next((t for t in things if id is not None and str(id).lower() in {str(t.get(k)).lower() for k in ("id", "identifier", "slugId") if t.get(k)}), None)

def full(thing):
    """A thing of DATA with every field a filter or a question may name: things in place of ids, connections as plain lists."""
    if thing in ISSUES:
        kids = lambda a: [full(i) for i in ISSUES if i["parent"] == thing["id"]]
        blocks = lambda of, by: {"id": uid(11, ISSUES.index(of) * 100 + ISSUES.index(by)), "type": "blocks", "issue": lambda a: full(by), "relatedIssue": lambda a: full(of)}
        return {**thing, "state": _by(STATES, thing["state"]), "labels": [full(_by(LABELS, l)) for l in thing["labels"]], "parent": full(_by(ISSUES, thing["parent"])), "children": kids,
                "project": lambda a: full(_by(PROJECTS, thing["project"])), "team": lambda a: full(_by(TEAMS, thing["team"])), "projectMilestone": _by(MILESTONES, thing["projectMilestone"]),
                "assignee": {**_by(USERS, thing["assignee"]), "isMe": thing["assignee"] == USERS[0]["id"]} if thing["assignee"] else None, "searchableContent": thing["title"] + " " + thing["description"],
                "inverseRelations": lambda a: [blocks(thing, _by(ISSUES, b)) for b in thing["blockedBy"]], "relations": lambda a: [blocks(i, thing) for i in ISSUES if thing["id"] in i["blockedBy"]],
                "comments": lambda a: [full(c) for c in COMMENTS if c["issue"] == thing["id"]]}
    if thing in LABELS:
        return {**thing, "parent": full(_by(LABELS, thing["parent"]))}
    if thing in TEAMS:
        return {**thing, "states": lambda a: STATES, "labels": lambda a: [l for l in map(full, LABELS) if fc_lineargql.passes(l, a.get("filter"))]}
    if thing in PROJECTS:
        return {**thing, "status": {"name": thing["status"]}, "lead": _by(USERS, thing["lead"]), "teams": lambda a: [full(t) for t in TEAMS], "projectMilestones": lambda a: MILESTONES,
                "documents": lambda a: [full(d) for d in DOCUMENTS if d["project"] == thing["id"]], "issues": lambda a: _issues(a, lambda i: i["project"] == thing["id"])}
    if thing in DOCUMENTS:
        return {**thing, "project": lambda a: full(_by(PROJECTS, thing["project"]))}
    if thing in COMMENTS:
        return {**thing, "issue": lambda a: full(_by(ISSUES, thing["issue"])), "user": _by(USERS, thing["user"])}
    return thing

def _issues(arguments, of=lambda i: True):
    found = [i for i in ISSUES if of(i) and (arguments.get("includeArchived") or not i["archivedAt"])]
    found = sorted(found, key=lambda i: i[arguments.get("orderBy", "createdAt")], reverse=True)
    whole = lambda i: {k: v({}) if callable(v) and k in json.dumps(arguments.get("filter") or {}) else v for k, v in full(i).items()}
    return [t for t in map(whole, found) if fc_lineargql.passes(t, arguments.get("filter"))]

def key(query, variables):
    """What Linear's ordinary API answers to a question about DATA. RuntimeError "Entity not found: ..." for a thing it lacks."""
    q = fc_lineargql.parse(query, variables)
    def top(name, a):
        if q.operation == "mutation":
            return CHANGES[name](a)
        one = {"issue": ISSUES, "project": PROJECTS, "document": DOCUMENTS, "team": TEAMS, "comment": COMMENTS}
        if name in one:
            if not (found := _by(one[name], a["id"])):
                raise RuntimeError(f"Entity not found: {name.capitalize()}")
            return full(found)
        if name == "issues":
            return _issues(a)
        if name == "searchDocuments":
            return [full(d) for d in DOCUMENTS if a["term"].lower() in d["title"].lower()]
        if name == "viewer":
            return {**USERS[0], "organization": ORGANIZATION, "teams": [full(t) for t in TEAMS]}
        return [t for t in map(full, {"projects": PROJECTS, "teams": TEAMS, "users": USERS}[name]) if fc_lineargql.passes(t, a.get("filter"))]
    def field(of, name, a):
        if of is None:
            return top(name, a)
        if name not in of:
            raise fc_lineargql.Unknown(name)
        return of[name](a) if callable(of[name]) else of[name]
    return fc_lineargql.shaped((q.field,), None, field)

def both(test, fc_auth, fc_signin, fc_signlinear, fc_linearagent):
    """ask(query, variables), which asks through both doors, checks that the answers are equal but for the order of a list that names no order and
    for cursors, and gives the answer; a change has to leave the same workspace too. `ask.kit` is the Agent, with what each tool was sent in `ran`."""
    kit, path = linear_agent_kit.use(test, fc_auth, fc_signin, fc_signlinear)
    kit.answers = dict(TOOLS)
    def even(v):
        if isinstance(v, dict):
            return {k: bool(x) if k == "endCursor" else even(x) for k, x in v.items()}
        return sorted((even(x) for x in v), key=lambda x: json.dumps(x, sort_keys=True)) if isinstance(v, list) else v
    def ask(query, variables=None):
        before = copy.deepcopy(DATA)
        got = fc_linearagent.answer(path, "acme", query, variables or {}, time.monotonic() + 60)
        after = copy.deepcopy(DATA)
        put(before)
        test.assertEqual(even(got), even(key(query, variables or {})))
        test.assertEqual(after, DATA)
        return got
    test.addCleanup(put, copy.deepcopy(DATA))
    ask.kit, ask.path = kit, path
    return ask


TOOLS = {}  # tool -> its answer for the arguments, a text for a refusal; see linear_agent_kit.Agent.answers


# ---------- group: teams, people, labels, files, the viewer ----------
TOOLS["GetCurrentUser"] = lambda a: {"user": {"id": USERS[0]["id"], "name": USERS[0]["name"], "email": USERS[0]["email"], "organization": {"id": ORGANIZATION["id"], "name": "Acme", "slug": "acme", "url": "https://linear.app/acme"}}}


# ---------- group: reading tickets ----------


# ---------- group: writing tickets and relations ----------
def _window(rows, how):
    at, most = (how.get("offset", 0), how.get("limit", 50)) if isinstance(how, dict) else (0, 50)
    return {"page": {"offset": at, "count": len(rows[at:at + most]), "totalCount": len(rows), "hasMore": at + most < len(rows)}, "items": rows[at:at + most]}

OTHERS = []  # (type, issue, relatedIssue) of every relation that does not block
DATA.append(OTHERS)

def _relations(i):
    out = [("blockedBy", b) for b in i["blockedBy"]] + [("blocking", x["id"]) for x in ISSUES if i["id"] in x["blockedBy"]]
    out += [(type + "Of" if type == "duplicate" else type, b if a == i["id"] else a) for type, a, b in OTHERS if i["id"] in (a, b)]
    return [{"type": type, "issue": {"id": id, "identifier": _by(ISSUES, id)["identifier"]}} for type, id in out]

def _ticket_row(i, asked):
    """A ticket as the tool shows it. The merge keeps the reading group's when that one has these fields too."""
    whole = {"id": i["id"], "identifier": i["identifier"], "description": i["description"], "team": {"id": i["team"]},
             "labels": _window([{"id": l["id"], "name": l["name"], "parent": l["parent"] and {"id": l["parent"]}} for l in (_by(LABELS, x) for x in i["labels"])], asked.get("labels")),
             "relations": _window(_relations(i), asked.get("relations"))}
    if isinstance(asked.get("description"), dict):
        whole["description"] = "\n".join(i["description"].split("\n")[:asked["description"]["limit"]])
    return {name: whole[name] for name in asked}

def _tickets(a):
    rows = [_ticket_row(i, a["selectByType"]["Issue"]) for e in a["entities"] if (i := _by(ISSUES, e["id"]))]
    return {"entities": rows} if rows else "Entity not found"

def _labels_listed(a):
    rows = [{"id": l["id"], "groupType": l["groupType"], "parent": l["parent"] and {"id": l["parent"]}} for l in LABELS]
    return {"labels": rows[a["skip"]:a["skip"] + a["limit"]], "page": {"hasMore": a["skip"] + a["limit"] < len(rows)}}

NAMES = {"title": "title", "priority": "priority", "state": "stateId", "assignee": "assigneeId", "milestone": "projectMilestoneId", "parent": "parentId", "project": "projectId"}
FIELD = {**{name + "Id": name for name in ("state", "assignee", "projectMilestone", "parent", "project", "team")}, "labelIds": "labels"}

def _as_key(sent):
    """What a tool was sent, under the names of the ordinary API."""
    return {NAMES[k]: v["id"] if isinstance(v, dict) else v for k, v in sent.items() if k in NAMES}

def _put_fields(ticket, given):
    for name, value in given.items():
        if name in ("addedLabelIds", "removedLabelIds"):
            ticket["labels"] = [l for l in ticket["labels"] if l not in value] + (value if name == "addedLabelIds" else [])
        else:
            ticket[FIELD.get(name, name)] = value

def _relate(ticket, how, other):
    if how == "unrelatedTo":
        for one, two in ((ticket, other), (_by(ISSUES, other), ticket["id"])):
            one["blockedBy"] = [b for b in one["blockedBy"] if b != two]
        OTHERS[:] = [o for o in OTHERS if {*o[1:]} != {ticket["id"], other}]
    elif how in ("isBlocking", "isBlockedBy"):
        blocked, by = (_by(ISSUES, other), ticket["id"]) if how == "isBlocking" else (ticket, other)
        blocked["blockedBy"].append(by)
    else:
        OTHERS.append(({"isRelatedTo": "related", "isDuplicateOf": "duplicate"}[how], ticket["id"], other))

def _update_ticket(a):
    ticket = _by(ISSUES, a["issue"]["id"])
    _put_fields(ticket, _as_key(a))
    for step in a.get("labels", ()):
        _put_fields(ticket, {"addedLabelIds" if step["type"] == "add" else "removedLabelIds": step["ids"]})
    if "description" in a:
        ticket["description"] = a["description"][0]["value"]
    for step in a.get("issueRelations", ()):
        _relate(ticket, *next(iter(step.items())))
    return {"issue": {"id": ticket["id"], "identifier": ticket["identifier"]}}

def _update_by_key(a):
    _put_fields(_by(ISSUES, a["id"]), a["input"])
    return {"success": True}

TOOLS.update({"RetrieveEntities": _tickets, "ListIssueLabels": _labels_listed, "UpdateIssue": _update_ticket})
CHANGES["issueUpdate"] = _update_by_key

def _new_ticket(given):
    ISSUES.append(_issue(8, "", 1, []))
    _put_fields(ISSUES[-1], {"projectId": None, "priority": 0, **given})
    return {"id": ISSUES[-1]["id"], "identifier": "ENG-8"}

def _comment(issue, body):
    COMMENTS.append({"id": uid(10, 9), "issue": issue, "body": body, "createdAt": "2026-12-22T08:00:00.000Z", "user": USERS[0]["id"]})
    return {"success": True}

def _uncomment(id):
    COMMENTS[:] = [c for c in COMMENTS if c["id"] != id]
    return {"success": True}

TOOLS.update({"CreateIssue": lambda a: {"issue": _new_ticket({**_as_key(a), "teamId": a["team"]["id"], "description": a.get("description", ""), "labelIds": [l["id"] for l in a.get("labels", ())]})},
              "PostComment": lambda a: {"comment": _comment(a["target"]["id"], a["body"]) and {"id": uid(10, 9)}}, "DeleteComment": lambda a: _uncomment(a["comment"]["id"])})
CHANGES.update({"issueCreate": lambda a: {"success": True, "issue": _new_ticket(a["input"])}, "commentCreate": lambda a: _comment(a["input"]["issueId"], a["input"]["body"]),
                "commentDelete": lambda a: _uncomment(a["id"])})

def _relate_by_key(a):
    a = a["input"]
    _relate(_by(ISSUES, a["issueId"]), {"blocks": "isBlocking", "duplicate": "isDuplicateOf"}[a["type"]], a["relatedIssueId"])
    return {"success": True}

def _unblock_by_key(a):
    _, by, blocked = a["id"].split(":")  # the door's own id, since the two doors do not share one
    _by(ISSUES, blocked)["blockedBy"].remove(by)
    return {"success": True}

CHANGES.update({"issueRelationCreate": _relate_by_key, "issueRelationDelete": _unblock_by_key})


# ---------- group: comments, projects, milestones, documents ----------
