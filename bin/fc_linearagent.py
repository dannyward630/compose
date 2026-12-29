"""Linear for a workspace that is signed in in the browser: compose's own GraphQL questions, answered with the tools of Linear's server for
agents, in the shape they ask for. This is the ONE module that knows a tool's name, its inputs and how its answer is read: after a change
by Linear, only this file and tests/linear_agent change. Nothing on a pasted key's way imports it (fc_linearapi.linear_gql does, once it
holds a sign-in).

A *thing* is a dict under GraphQL's names. A value may be a function of the field's arguments, called only when it is asked for.
ROOTS holds the resolver of each root field, FIELDS how each field of a kind is selected from a tool and read from its row."""
import fc_linearmcp, fc_lineargql

Unknown, Refused = fc_lineargql.Unknown, fc_linearmcp.Refused
PAGE = 50    # the most rows a listing tool gives at once
BATCH = 10   # the most things RetrieveEntities takes at once
CHANGED = "Linear changed how its tools work, and this compose is older than that change. Update compose, or use a key meanwhile."

ROOTS = {}     # (operation, root field) -> resolver(door, field): the thing, the whole list of a connection, or None
FIELDS = {}    # kind, as RetrieveEntities names it -> {GraphQL name: (the tool's name, True or the nested selection, read(value, row, door))}
EXPECTED = {"RetrieveEntities": ["entities.type", "entities.id", "selectByType"]}
               # tool -> what compose sends it, for altered(): an input's name, a nested one's by dots, and lists are passed through; or a dict,
               # one object as compose sends it, with True for any value: {"view": {"type": "Project", "projectId": True}}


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
