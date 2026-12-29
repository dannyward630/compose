"""Linear for a workspace that is signed in in the browser: compose's own GraphQL questions, answered with the tools of Linear's server for
agents, in the shape they ask for. This is the ONE module that knows a tool's name, its inputs and how its answer is read: after a change
by Linear, only this file and tests/linear_agent change. Nothing on a pasted key's way imports it (fc_linearapi.linear_gql does, once it
holds a sign-in).

A *thing* is a dict under GraphQL's names. A value may be a function of the field's arguments, called only when it is asked for.
ROOTS holds the resolver of each root field, FIELDS how each field of a kind is selected from a tool and read from its row."""
import fcntl, hashlib, json, time
from pathlib import Path
import fc_auth, fc_linearmcp, fc_lineargql, fc_pace

Unknown, Refused = fc_lineargql.Unknown, fc_linearmcp.Refused
PAGE = 50    # the most rows a listing tool gives at once
BATCH = 10   # the most things RetrieveEntities takes at once
CHANGED = "Linear changed how its tools work, and this compose is older than that change. Update compose, or use a key meanwhile."

ROOTS = {}     # (operation, root field) -> resolver(door, field): the thing, the whole list of a connection, or None
FIELDS = {}    # kind, as RetrieveEntities names it -> {GraphQL name: (the tool's name, True or the nested selection, read(value, row, door))}
# tool -> what compose sends it, for altered(): an input's name, a nested one's by dots, and lists are passed through; or a dict, one object as
# compose sends it, with True for any value: {"view": {"type": "Project", "projectId": True}}
EXPECTED = {"RetrieveEntities": ["entities.type", "entities.id", "selectByType"]}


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
        if tool in kept(self.path, self.holder)["altered"]:
            self._look(daily)
            if tool in kept(self.path, self.holder)["altered"]:
                raise Changed
        try:
            out = fc_linearmcp.call(self.path, self.holder, tool, arguments, write, self.deadline)
        except Refused as e:
            if e.suspect:
                self._look(again)
                if tool in kept(self.path, self.holder)["altered"]:
                    raise Changed from None
            raise
        self._look(daily)  # after a call that was answered: with no network nothing is tried and nothing waits
        return out

    def _look(self, how):
        """A look at the list of tools, when all the time it may take is left: an answer Linear gave is never lost to it."""
        if self.deadline - time.monotonic() > fc_linearmcp.LIST_SECONDS:
            how(self.path, self.holder)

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

# ---------- whether the tools are still as compose knows them ----------
def altered(listed, needed=None):
    """The tools of EXPECTED, or of `needed`, that the server's list no longer has as compose uses them: gone, without an input or a value compose
    sends, or with a required input compose does not send. An error when a schema is written in a way this does not know."""
    tools = {t.get("name"): t for t in listed}
    return [t for t in (EXPECTED if needed is None else needed) if t not in tools or not _taken(tools[t]["inputSchema"], EXPECTED.get(t, ()))]

def _taken(schema, entries):
    """Whether a tool's schema takes all `entries` of EXPECTED. A required input inside an object counts as sent when any name by dots sends it."""
    names, objects = {}, [({}, {})]
    for entry in entries:
        if isinstance(entry, str):
            sent, at = True, names
            for name in entry.split("."):
                at = at.setdefault(name, {})
            for name in reversed(entry.split(".")):
                sent = {name: sent}
            objects.append((sent, {}))
        else:
            objects.append((entry, entry))
    tops = {name: {} for sent, _ in objects for name in sent}
    return all(_fits(schema, sent, {**tops, **names, **whole}, schema) for sent, whole in objects)

def _fits(schema, sent, names, root):
    """Whether one form of the JSON schema takes `sent`, True for any value; `names` is all that compose sends at this place, nested."""
    if isinstance(sent, list):
        return all(_fits(schema, one, one, root) for one in sent)
    if isinstance(schema, bool) or "allOf" in schema:  # Linear uses no allOf: what is not understood is no finding
        return schema is not False
    if "$ref" in schema:
        found = root
        for part in schema["$ref"].split("/")[1:]:
            found = found[part]
        if not _fits(found, sent, names, root):
            return False
    if schema.get("not") == {} or any(word in schema and not any(_fits(form, sent, names, root) for form in schema[word]) for word in ("anyOf", "oneOf")):
        return False
    if "items" in schema:
        return _fits(schema["items"], sent, names, root)
    if sent is True:
        return True
    kinds = schema.get("type") or ["object", "string"]
    if isinstance(sent, (dict, str)) and ("object" if isinstance(sent, dict) else "string") not in ([kinds] if isinstance(kinds, str) else kinds):
        return False
    if not isinstance(sent, dict):
        return sent in schema.get("enum", [sent]) and sent == schema.get("const", sent)
    known, more = schema.get("properties", {}), schema.get("additionalProperties")
    rest = more if isinstance(more, dict) else not known and more is not False  # beside known names, one more would be dropped without a word
    return set(schema.get("required", ())) <= set(names) and all(
        _fits(known.get(name, rest), value, names[name], root) and _fits(schema.get("propertyNames", True), name, name, root) for name, value in sent.items())


# What the last look found is kept beside auth.json, a file for each holder of a sign-in: {MINE: {"at": when, "altered": [tools], "failed": when a
# look last failed}}. Only a sign-in has one. Another version of compose on this Mac keeps its own entry, and an updated one starts without.
MINE = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]  # this module decides what is altered, so it is the version that counts
AGAIN = 600  # seconds until a look that failed is tried again
FRESH = 60   # seconds in which a refusal asks for no second look

def _file(path, holder):
    return Path(path).with_name(f"linear-tools-{holder}.json")

def _entries(path, holder):
    """The sound entries of the file; {} when it is missing or damaged."""
    sound = lambda e: isinstance(e, dict) and isinstance(e.get("altered"), list) and all(isinstance(e.get(k), (int, float)) and 0 <= e[k] < 1e11 for k in ("at", "failed"))
    try:
        found = json.loads(_file(path, holder).read_text())
    except (OSError, ValueError, RecursionError):
        return {}
    return {version: e for version, e in found.items() if sound(e)} if isinstance(found, dict) else {}

def kept(path, holder):
    return _entries(path, holder).get(MINE) or {"at": 0, "altered": [], "failed": 0}

def _keep(path, holder, **new):
    others = {version: e for version, e in _entries(path, holder).items() if abs(time.time() - e["at"]) < 86400}
    fc_auth.write_auth(_file(path, holder), {**others, MINE: {**kept(path, holder), **new}})

def look(path, holder):
    """Ask for the list, compare it and keep what was found. It raises what fc_linearmcp.tools does."""
    found = altered(fc_linearmcp.tools(path, holder))
    _keep(path, holder, at=time.time(), altered=found, failed=0)

def _due(path, holder):
    """Whether this day, by the Mac's clock, has had no look yet; a clock that went back is another day too."""
    last, now = kept(path, holder), time.time()
    return time.localtime(last["at"])[:3] != time.localtime(now)[:3] and not 0 <= now - last["failed"] < AGAIN

def daily(path, holder):
    """The first look of a day, by one process while the others go on without waiting. Nothing it runs into reaches the caller, and what was found
    before stands until a look succeeds."""
    if not _due(path, holder):
        return
    try:
        held = fc_auth.held(fc_auth.read_auth(path), holder, "linear")
        if not held or held[:2] != ("link", holder) or not held[2].get("access"):
            return  # a key; or a sign-in that is not stored yet, for which signed_in() looks
        fc_pace.pace_dir().mkdir(parents=True, exist_ok=True)
        with open(fc_pace.pace_dir() / f"linear-tools-{holder}.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _due(path, holder):
                try:
                    look(path, holder)
                except Exception:  # noqa: BLE001
                    _keep(path, holder, failed=time.time())
    except Exception:  # noqa: BLE001  another process is at it, or a file cannot be read or written
        pass

def again(path, holder):
    """The look after a refusal that may be about the tool, unless one was just made."""
    if not 0 <= time.time() - kept(path, holder)["at"] < FRESH:
        try:
            look(path, holder)
        except Exception:  # noqa: BLE001  the refusal is told as it is
            pass

def signed_in(path, holder):
    """The look at a new sign-in, which may be for another Linear workspace: what an earlier one found never stands."""
    try:
        _file(path, holder).unlink(missing_ok=True)
        look(path, holder)
    except Exception:  # noqa: BLE001  the first use looks then
        pass

def problem(path, holder):
    """The sentence for a person while a tool compose uses is altered, else None."""
    return CHANGED if kept(path, holder)["altered"] else None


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
