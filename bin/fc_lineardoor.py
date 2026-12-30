"""What the resolvers of the browser sign-in's door to Linear share (fc_linearagent): the tools of Linear's server for agents, and how a question's
fields are selected from them and read from their answers. How each thing of Linear's looks there is in fc_linearteams, fc_linearedits,
fc_lineardocs and fc_linearissues: after a change by Linear, only these files and tests/linear_agent change.

A *thing* is a dict under GraphQL's names. A value may be a function of the field's arguments, called only when it is asked for.
ROOTS holds the resolver of each root field, FIELDS how each field of a kind is selected from a tool and read from its row."""
import time
import fc_linearmcp, fc_lineargql, fc_lineartools

Unknown, Refused, Changed = fc_lineargql.Unknown, fc_linearmcp.Refused, fc_lineartools.Changed
expect, ID, TEXT = fc_lineartools.expect, fc_lineartools.ID, fc_lineartools.TEXT
PAGE = 50    # the most rows a listing tool gives at once
BATCH = 10   # the most things RetrieveEntities takes at once
NO_TEXT = "<empty>"  # what Linear's server gives as the body of a document without a text (2026-12-30)


class Once(dict):
    """A table each group of resolvers adds its own to: a name that is taken already is refused, else the later group would replace the other's in silence."""
    def __setitem__(self, name, value):
        if name in self:
            raise KeyError(f"{name} is here twice")
        super().__setitem__(name, value)


ROOTS = Once()   # (operation, root field) -> resolver(door, field): the thing, the whole list of a connection, or None
FIELDS = Once()  # kind, as RetrieveEntities names it -> {GraphQL name: (the tool's name, True or the nested selection, read(value, row, door))};
                 # the tool's name is None for a field made of several, and the selection then a function that gives all of them by name
MAYBE = Once()   # kind -> the tool's names of what may be empty, and which Linear may then leave out (to confirm with the real server: an empty one that was looked at came as null)

# what this module itself calls; a group adds the calls it makes
expect("RetrieveEntities", {"entities": [{"type": "Issue", "id": "ENG-1"}], "selectByType": {"Issue": {"id": True}}})


class Door:
    """The tools, for one question of the workspace `holder`: nothing is sent after `deadline` (time.monotonic())."""
    def __init__(self, path, holder, deadline):
        self.path, self.holder, self.deadline = path, holder, deadline
        self.busy = False  # a text is being checked for a write, which has to leave right after: no look at the tools in between

    def read(self, tool, arguments, **how):
        return self._call(tool, arguments, False, **how)

    def write(self, tool, arguments, **how):
        """As `read`, for a tool that changes something: an OSError when it may have gone through."""
        return self._call(tool, arguments, True, **how)

    def _call(self, tool, arguments, write, **how):
        if tool in fc_lineartools.kept(self.path, self.holder)["altered"]:
            self._look(fc_lineartools.daily)
            if tool in fc_lineartools.kept(self.path, self.holder)["altered"]:
                raise Changed
        try:
            out = fc_linearmcp.call(self.path, self.holder, tool, arguments, write, self.deadline, **how)
        except Refused as e:
            if e.suspect:
                self._look(fc_lineartools.again)
                if tool in fc_lineartools.kept(self.path, self.holder)["altered"]:
                    raise Changed from None
            raise
        self._look(fc_lineartools.daily)  # after a call that was answered: with no network nothing is tried and nothing waits
        return out

    def _look(self, how):
        """A look at the list of tools, when all the time it may take is left: an answer Linear gave is never lost to it."""
        if not self.busy and self.deadline - time.monotonic() > fc_lineartools.LOOK_SECONDS:
            how(self.path, self.holder)

    def pages(self, tool, arguments, most=PAGE, enough=None):
        """Every row a listing tool has, from all its pages, or up to the page with a row that is `enough`. Each page begins with the last row of
        the one before: when it is another one, the list moved in between, so a row may have been skipped, and it is read again from the start.
        What was read from several pages ends with a look at the first one again: a row that is there now and was not read came from a page still
        to be read, while another one's end kept the pages in step."""
        first = {**arguments, "limit": most, "skip": 0}
        for _ in range(3):
            out = []
            while True:
                answer = self.read(tool, {**arguments, "limit": most, "skip": max(0, len(out) - 1)})
                found = rows(answer)
                more = follows(answer, max(0, len(out) - 1), most)
                if not all(row.get("id") for row in found):
                    raise Changed
                if out and (not found or found[0]["id"] != out[-1]["id"]):
                    break
                out += found[1:] if out else found
                if not more or enough and any(map(enough, found)):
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
        if kind == "Document":
            found = [{**row, "body": ""} if row.get("body") == NO_TEXT else row for row in found]
        if len(ids) == len(found) == 1:  # also one asked for by its slug, its address or a former identifier
            return found
        by = {str(row.get(k)).lower(): row for row in found for k in ("id", "identifier", "url") if row.get(k)}
        return [by.get(str(i).lower()) or (self._some(kind, [i], select)[0] if len(ids) > 1 else None) for i in ids]  # one that an answer about several lacks is asked for alone: only that says it is gone


# ---------- reading an answer ----------
def rows(answer):
    """The one list an answer holds: `issues`, `projects`, `entities`, each tool by a name of its own."""
    lists = [v for k, v in answer.items() if isinstance(v, list)]
    if len(lists) != 1 or not all(isinstance(r, dict) for r in lists[0]):
        raise Changed
    return lists[0]

def follows(answer, at, most):
    """Whether more follow the page of `most` rows that begins at `at`. ListProjects does not say so: then a full page is not the last one before the
    next was asked for, since its `totalCount` may be of the page alone, and a shorter one is when that count is reached."""
    page, total = answer.get("page"), answer.get("totalCount")
    if isinstance(page, dict) and isinstance(page.get("hasMore"), bool):
        return page["hasMore"]
    if not isinstance(page, dict) or type(total) is not int or page.get("offset") != at:
        raise Changed
    return len(rows(answer)) >= most or at + len(rows(answer)) < total

def nodes(connection):
    """What is selected of each thing of a connection."""
    return next((part.tree for part in connection.tree if part.name == "nodes"), ())

def items(value):
    """The things of a list inside a row, plain or in a window."""
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        return value["items"]
    if not isinstance(value, list):
        raise Changed
    return value

def whole(value):
    """The things of a list inside a row, when the row holds all of them."""
    if isinstance(value, dict) and (value.get("page") or {}).get("hasMore") is not False:
        raise Changed
    return items(value)

def missing(refused):
    """Whether a refusal says that a thing is not there, and not a field or a tool. RetrieveEntities refuses nothing then: it leaves the thing out. To
    confirm with the real server: the words of the other tools."""
    return not refused.suspect and ("not found" in refused.text.lower() or "does not exist" in refused.text.lower())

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
    """The row of a tool as a thing of `kind`: each field is read when it is asked for, and one that was selected and is not there is Changed,
    or None when it may be empty (MAYBE). A `read` that gives a function is called with the field's arguments: a connection that takes a filter."""
    def value(name, how, read):
        def get(arguments):
            if name and name not in row and name not in MAYBE.get(kind, ()):
                raise Changed
            out = read(row.get(name), row, door)
            return out(arguments) if callable(out) else out
        return get
    return row and {field: value(*spec) for field, spec in FIELDS[kind].items()}

def plain(value, row, door):
    return value

def root(name, operation="query"):
    def known(resolver):
        ROOTS[operation, name] = resolver
        return resolver
    return known

def field_of(of, name, arguments):
    if name not in of:
        raise Unknown(name)
    value = of[name]
    return value(arguments) if callable(value) else value
