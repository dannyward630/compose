"""The safe edit, by which no text is written over but the one it was made from, and changes to tickets, their comments and relations, for a
workspace that is signed in in the browser (fc_linearagent)."""
import collections, re, sys, threading, time
import fc_lineardoor, fc_linearstore, fc_lineartags, fc_linearteams, fc_linearwait

Unknown, Changed, PAGE = fc_lineardoor.Unknown, fc_lineardoor.Changed, fc_lineardoor.PAGE
expect, ID, TEXT = fc_lineardoor.expect, fc_lineardoor.ID, fc_lineardoor.TEXT
root, items, UUID = fc_lineardoor.root, fc_lineardoor.items, fc_linearstore.UUID


# ---------- what was given out, and is about to be changed ----------
TEXTS = {"Issue": ("description", "ticket"), "Document": ("body", "document"), "Project": ("content", "project")}  # kind -> (the tool's field with its text, a person's word)
_given = threading.local()  # each thread edits what it read itself: another's later read must not vouch for its edit

def _memory():
    return _given.__dict__.setdefault("out", {})

def gave(kind, id, text):
    """Remember that `text`, as the tool gave it, is what the thing with this UUID was given out with. Only for what a question asks for by itself, or
    a row of its list: never for a child, a parent or a blocker inside another thing, for no edit is made from that."""
    at, text = (kind, id.lower()), text or ""
    stale = _memory().get(("replaced", *at))  # Linear may serve the text from before our own write for a while
    _memory()[at] = [t for t in _memory().get(at, []) if t not in (text, stale)] + [text]

def given(kind, id, text):
    """`gave`, for a text on its way to whoever asked for it: what they get has links in the place of Linear's tags (fc_lineartags)."""
    out, links = fc_lineartags.shown(text)
    gave(kind, id, text)
    kept = _memory().setdefault(("links", kind, id.lower()), {})
    kept.update({link: tag if kept.get(link, tag) == tag else None for link, tag in links.items()})
    return out

def as_linear(kind, id, text):
    """A text about to be written, with the tags back that `given` made links of: a mention stays the one it was."""
    links = _memory().pop(("links", kind, id.lower()), {})
    out, unclear = fc_lineartags.tagged(text, links)
    if unclear:
        raise fc_linearwait.TextChanged(f"The text names {unclear[0]} in two ways, and Compose cannot tell which one to keep, so nothing was written. Change it in Linear.")
    if None in links:
        raise fc_linearwait.TextChanged("Compose could not keep each mention in this text as it is, so nothing was written. Change it in Linear.")
    return out

def forget_readings():
    """For a process that goes on for hours: what this thread read before is no longer what its next edits are made from."""
    _memory().clear()

def found(door, kind, id, select):
    """The row of the one thing `id` names, with everything selected in it."""
    row = door.entities(kind, [id], {"id": True, **select})[0]
    if not row:
        raise RuntimeError(f"Entity not found: {kind}")
    if any(name not in row for name in ("id", *select)):
        raise Changed
    return row

def replace(door, kind, id, new, tool, arguments):
    """door.write, for a change that puts `new` in the place of the text of the thing with this UUID: every time it is about to leave, `check`
    looks whether that is still the text the edit was made from. One reading is good for one edit, since Linear may keep a text otherwise
    than it was written."""
    read = _memory().pop((kind, id.lower()), [])
    def before():
        door.busy = True
        try:
            check(door, kind, id, read, new)
        finally:
            door.busy = False
    answer = door.write(tool, arguments, before=before)
    _memory()["replaced", kind, id.lower()] = read[-1]
    return answer

REMARK = 40  # characters of a remark at most

def _whole(part, text):
    """Whether the window of the lines of `text` from its last one on, asked for as `part`, proves that Linear showed that text to its end. It is a plain
    string: that line, and on a line of its own after or before it, with a blank line between at most, a remark with three numbers: the line it begins with
    (counted from 1, or from 0 as it was asked for) and twice the number of lines there are, as in "[Lines 7-7 of 7]". Only the numbers are looked at:
    its words and its place are not proven. A thing without a text has a window without one."""
    if not text and part == text:
        return True
    if text is None or not isinstance(part, str):
        return False
    lines = text.split("\n")
    last, remark, count = re.escape(lines[-1]), r"([^\r\n]{1,%d})" % REMARK, len(lines)
    found = re.fullmatch(rf"{last}\n\n?{remark}|{remark}\n\n?{last}", part)
    return bool(found) and [int(n) for n in re.findall(r"[0-9]+", found[1] or found[2])] in ([count] * 3, [count - 1, count, count])

def _form(part, text):
    """For the sentence that refuses an edit: what Linear put after or before the last line of `text`, its letters as x and its digits as 9, never a word of a text."""
    last = (text or "").split("\n")[-1]
    if text is None or not isinstance(part, str):
        return ""
    line = "" if last.strip() else "\n"  # beside a blank line anything may be a person's, so only what is on a line of its own is told
    mask = lambda beside: "".join("\\n" if c == "\n" else "9" if c.isdigit() else "x" if c.isalpha() else c if " " <= c <= "~" else "?" for c in beside)
    if part == last:
        return ""
    form = f"<the last line>{mask(part[len(last):][:REMARK + 20])}" if part.startswith(last + line) else f"{mask(part[:len(part) - len(last)][-REMARK - 20:])}<the last line>" if part.endswith(line + last) else ""
    return f" Linear wrote, with x for each letter and 9 for each digit: {form}" if form else ""

def _holds(new, old, now):
    """Whether `new` keeps what is different between the readings `old` and `now`, line by line: then it loses nothing, whichever it was made from."""
    was, there, will = (collections.Counter(line for line in t.split("\n") if line.strip()) for t in (old, now, new))
    moved = [line for line in was | there if was[line] != there[line]]
    return bool(moved) and all(will[line] >= there[line] if there[line] > was[line] else will[line] <= there[line] for line in moved)

def check(door, kind, id, read, new):
    """Raise TextChanged unless the text of a thing was shown whole and is still the one last given out, of all those in `read`, and `new` was made from it.
    The comparison comes last: between it and the write nothing else is asked, so nobody's change in between is lost to a wait."""
    name, word = TEXTS[kind]
    def look(how):
        row = door.entities(kind, [id], {"id": True, name: how, **({"identifier": True} if kind == "Issue" else {})})[0]
        if not row:
            raise RuntimeError(f"Entity not found: {kind}")
        return row
    # an answer may leave a text out, or cut a long one, and not say so: what it did not show would be deleted
    end = look({"offset": (read[-1] if read else "").count("\n"), "limit": PAGE})
    which = end.get("identifier") or f"the {word}"
    if not read:
        raise fc_linearwait.TextChanged(f"Read {which} first: this command has not seen its text, so nothing was written.")
    row = look(True)
    now = row.get(name)
    if not isinstance(now, (str, type(None))):
        raise Changed
    if read[-1] != (now or "") or not all(_holds(new, old, read[-1]) for old in read[:-1]):
        raise fc_linearwait.TextChanged(f"{which[0].upper()}{which[1:]} changed meanwhile, so nothing was written. Read it again and repeat the edit.")
    if name not in row or name not in end or not _whole(end[name], now):
        raise fc_linearwait.TextChanged(f"Compose cannot tell whether Linear showed it the whole text of {which}, so nothing was written. Change it in Linear.{_form(end.get(name), now)}")

def labels_given(part):
    """Remember the labels each ticket in an answer was given out with: its list may have been cut, and a write of the whole list must spare the rest."""
    if isinstance(part, dict) and part.get("id") and isinstance(part.get("labels"), dict):
        labels = part["labels"].get("nodes") or []
        if all("id" in label for label in labels):
            _memory()["labels", part["id"].lower()] = [label["id"] for label in labels]
    for inner in part.values() if isinstance(part, dict) else part if isinstance(part, list) else ():
        labels_given(inner)


# ---------- changes to a ticket ----------
_ticket = {"issue": {"id": ID}}
_window = lambda select, **how: {"offset": 0, "limit": PAGE, "select": {"id": True, **select}, **how}
expect("RetrieveEntities", *({"entities": [{"type": "Issue", "id": ID}], "selectByType": {"Issue": {"id": True, "description": {"offset": 0, "limit": PAGE}, "team": {"select": {"id": True}},
    "labels": _window({"group": {"select": {"id": True}}}, offset=at), "relations": _window({"issue": {"select": {"id": True}}}, offset=at)}}} for at in (0, PAGE)))
expect("UpdateIssue", _ticket, {**_ticket, "title": TEXT, "priority": 1, "state": {"id": ID}, "assignee": {"id": ID}, "milestone": {"id": ID}, "parent": {"id": ID}, "project": {"id": ID},
                                "labels": [{"type": "remove", "ids": [ID]}, {"type": "add", "ids": [ID]}], "description": [{"type": "replace", "value": TEXT}]},
       {**_ticket, "assignee": None, "milestone": None, "parent": None, "project": None},
       *({**_ticket, "issueRelations": [{how: ID}]} for how in ("isBlocking", "isDuplicateOf", "unrelatedTo")))
expect("CreateIssue", {"title": TEXT, "team": {"id": ID}},
       {"title": TEXT, "team": {"id": ID}, "description": TEXT, "project": {"id": ID}, "state": {"id": ID}, "labels": [{"id": ID}], "priority": 1, "milestone": {"id": ID}, "assignee": {"id": ID}, "parent": {"id": ID}})
expect("PostComment", {"body": TEXT, "target": {"type": "Issue", "id": ID}})

RELATIONS = {  # (a relation's type as a ticket shows it, its direction), in small letters -> (GraphQL's type, whether the ticket is its `issue`).
    # A blocker read the wrong way round starts work too early, so another pair is Changed
    ("blocks", "outbound"): ("blocks", True), ("blockedby", "inbound"): ("blocks", False), ("related", "outbound"): ("related", True), ("related", "inbound"): ("related", True),
    ("duplicate", "outbound"): ("duplicate", True), ("duplicate", "inbound"): ("duplicate", False)}
RELATED = {"relationType": True, "direction": True}  # what `relation` reads of one

def relation(row):
    """What RELATIONS says of a relation in a ticket's list. Any other type or direction is Changed: it may mean a blocker."""
    if (known := RELATIONS.get(tuple(str(row.get(name)).lower() for name in RELATED))) is None:
        raise Changed
    return known

def relation_id(type, issue, relatedIssue):
    """The id the door gives out for a relation, since the tools have none: GraphQL's type and the UUIDs of its `issue` and its `relatedIssue`.
    fc_linearissues gives this one to whoever reads relations, and issueRelationDelete takes it apart."""
    return f"{type}:{issue}:{relatedIssue}"

INPUTS = {  # GraphQL's input -> (the tool's, whether it names a thing by its id, whether null clears it)
    "title": ("title", False, False), "priority": ("priority", False, False), "stateId": ("state", True, False), "assigneeId": ("assignee", True, True),
    "projectMilestoneId": ("milestone", True, True), "parentId": ("parent", True, True), "projectId": ("project", True, True)}
LABELS = ("labelIds", "addedLabelIds", "removedLabelIds")
_groups = {}  # a label's UUID -> the group it is in when a ticket takes only one of that group, else None

def _change(door, tool, arguments, ids, text=None):
    """door.write, or `replace` for a new `text` of the one ticket, after which no read is answered from before it, however it ended. `ids`: the
    tickets it changes, none when they are not known."""
    try:
        answer = door.write(tool, arguments) if text is None else replace(door, "Issue", ids[0], text, tool, arguments)
    finally:
        fc_linearstore.forget(door.path, door.holder, ids)
    return answer

def _asks(field, **known):
    """Before anything is sent: a change is asked only for what its answer will hold, each of `known` with the fields inside it."""
    for f in field.tree:
        for name, names in ((f.name, known), *((part.name, known.get(f.name, ())) for part in f.tree)):
            if name not in names:
                raise Unknown(name)

def _uuid(door, id):
    return id if UUID.fullmatch(id) else found(door, "Issue", id, {})["id"]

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
    """(the ticket, every thing of its list `name`), a window at a time. Each such list takes one."""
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
    if label not in _groups:
        labels = fc_linearteams.labels_of(door, team)
        many = {l["id"] for l in labels if l["groupType"] == "multiSelect"}
        _groups.update({l["id"]: l["parent"]["id"] if l["parent"] and l["parent"]["id"] not in many else None for l in labels})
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
    row, now = _every(door, id, "labels", {"id": True, "name": True, "group": {"select": {"id": True, "name": True}}}, {"identifier": True, "team": {"select": {"id": True}}})
    if not isinstance(row["team"], dict) or not row["team"].get("id") or any(l["group"] is not None and not (isinstance(l["group"], dict) and l["group"].get("id")) for l in now):
        raise Changed
    add, remove = given.get("addedLabelIds", []), given.get("removedLabelIds", [])
    if "labelIds" in given:
        seen = _memory().get(("labels", row["id"].lower()))
        if seen is None:
            raise RuntimeError(f"Read {row['identifier']} first: this command has not seen its labels, so nothing was written.")
        add, remove = [x for x in given["labelIds"] if x not in seen], [x for x in seen if x not in given["labelIds"]]
    have = {label["id"] for label in now}
    add, remove = [x for x in dict.fromkeys(add) if x not in have], [x for x in dict.fromkeys(remove) if x in have]
    _one_of_a_group(door, row["identifier"], row["team"]["id"], add, {label["group"]["id"]: f" (it has {fc_linearteams.own_name(label)})" for label in now if label["group"] and label["id"] not in remove})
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
        id = _uuid(door, id)
        text = as_linear("Issue", id, text)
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
        raise RuntimeError("A new ticket needs a team, and none was given, so nothing was sent to Linear.")
    sent["team"] = {"id": given["teamId"]}
    sent.update({"description": given["description"]} if given.get("description") else {})
    sent.update({"labels": [{"id": label} for label in given["labelIds"]]} if given.get("labelIds") else {})
    _one_of_a_group(door, "A ticket", given["teamId"], list(dict.fromkeys(given.get("labelIds") or ())), {})
    answer = _change(door, "CreateIssue", sent, [])
    made = answer.get("issue")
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

SAID = {("blocks", True): "blocks", ("blocks", False): "is blocked by", ("related", True): "is related to", ("duplicate", True): "is a duplicate of"}

def _between(door, a, b):
    """(the identifier of the ticket `a`, that of `b`, what `relation` says of each relation between them): Linear keeps one, and a new one takes its place."""
    row, shown = _every(door, a, "relations", {**RELATED, "issue": {"select": {"id": True, "identifier": True, "statusType": True}}}, {"identifier": True, "statusType": True})
    if any(r["issue"] is not None and not (isinstance(r["issue"], dict) and r["issue"].get("id")) for r in shown):
        raise Changed
    there = [r for r in shown if r["issue"] and r["issue"]["id"].lower() == b.lower()]
    return row["identifier"], there and there[0]["issue"].get("identifier") or "the other ticket", [relation(r) for r in there], {row["statusType"], *(r["issue"]["statusType"] for r in there)}

def _lost_duplicate(door, ids):
    """Say of a ticket that is under Duplicate and names no other: Linear keeps one relation between two tickets, so a duplicate that somebody set between
    compose's look and its change is gone, and only the state still tells of it."""
    for row in door.entities("Issue", ids, {"id": True, "identifier": True, "statusType": True, "relations": {"offset": 0, "limit": PAGE, "select": RELATED}}):
        if row and row.get("statusType") == "duplicate" and row["relations"]["page"].get("hasMore") is False and ("duplicate", True) not in map(relation, row["relations"]["items"]):
            print(f"{row['identifier']} is under Duplicate in Linear and names no ticket it is a duplicate of: this change may have taken that relation's place, so look at it in Linear", file=sys.stderr)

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
    for wait in (0.5, 1, 1, None):
        one, other, there, states = _between(door, a, b)
        if (given["type"], True) in there:
            return {"success": True}
        if not (twice := any(type == "duplicate" for type, _ in there)) or "duplicate" in states or wait is None:
            break
        time.sleep(wait)  # neither is under Duplicate any more: Linear is about to drop the relation, as after an undo has moved the ticket back
    if twice:
        raise RuntimeError(f"Linear has {one} and {other} as duplicates, and keeps one relation between two tickets, so nothing was changed. Take that one off in Linear first.")
    for before in there:
        print(f"Linear keeps one relation between two tickets: {one} {SAID[given['type'], True]} {other} takes the place of {one} {SAID[before]} {other}", file=sys.stderr)
    _change(door, "UpdateIssue", {"issue": {"id": a}, "issueRelations": [{how: b}]}, [a, b])  # both: a duplicate may move to another state
    if given["type"] != "duplicate":
        _lost_duplicate(door, [a, b])
    return {"success": True}

@root("issueRelationDelete", "mutation")
def _relation_delete(door, field):
    _asks(field, success=())
    type, a, b = (*str(field.arguments["id"]).split(":"), "", "")[:3]
    if not (UUID.fullmatch(a) and UUID.fullmatch(b)):
        raise Unknown(field.arguments["id"])
    one, other, there, _ = _between(door, a, b)
    if (type, True) not in there:
        raise RuntimeError("Entity not found: IssueRelation")
    if len(there) > 1:  # Linear takes off every relation between two tickets at once
        raise RuntimeError(f"{one} and {other} have another relation too, which would go with this one, so nothing was changed. Take it off in Linear.")
    _change(door, "UpdateIssue", {"issue": {"id": a}, "issueRelations": [{"unrelatedTo": b}]}, [a, b])
    return {"success": True}
