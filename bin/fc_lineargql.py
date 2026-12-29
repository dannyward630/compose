"""What a GraphQL question of compose's asks, for a workspace whose answers come from Linear's server for agents: `parse` reads the
question, `passes` decides whether a thing passes its filter, and `shaped` builds the answer in the shape it asks for. It takes only the
GraphQL compose uses and raises Unknown for the rest, never answering a part. It knows no tool and sends nothing."""
import collections, functools, json, os, re

Question = collections.namedtuple("Question", "operation field")  # "query" or "mutation", and its one root Field
Field = collections.namedtuple("Field", "name arguments tree")    # arguments by name, their variables put in; tree: the Fields selected inside, in order, () for a plain value

PAGE = 50     # what a connection without `first` holds at Linear
CURSORS = 200  # how many pages can still be continued; the oldest is forgotten first
ARGUMENTS = {"id", "filter", "first", "after", "orderBy", "includeArchived", "term", "input"}
WORDS = {"true": True, "false": False, "null": None}

class Unknown(RuntimeError):
    """A word of a question, a filter or an answer that is not understood here, in `word`."""
    def __init__(self, word):
        super().__init__(f"Compose cannot ask Linear this through a browser sign-in: it does not know what to do with '{word}' there.")
        self.word = str(word)


# ---------- the question ----------
_Variable = collections.namedtuple("_Variable", "name")
_TOKEN = re.compile(r'[\s,]*(?:(\.\.\.|[{}()\[\]:!=$]|-?\d+|\w+|"(?:[^"\\\n]|\\.)*")|(\S))')
_NAME = re.compile(r"[A-Za-z_]\w*")

class _Reader:
    def __init__(self, text):
        self.words = []
        for good, bad in _TOKEN.findall(text):
            if bad:
                raise Unknown(bad)
            self.words.append(good)
        self.at = 0

    def next(self):
        return self.words[self.at] if self.at < len(self.words) else "the end"

    def take(self, want=None):
        """The next word, which has to be `want`, or a name when nothing is wanted."""
        word = self.next()
        if word != want if want else not _NAME.fullmatch(word):
            raise Unknown(word)
        self.at += 1
        return word

    def many(self, start, end, one):
        """What `one` reads, again and again, between the words `start` and `end`."""
        self.take(start)
        out = []
        while self.next() != end:
            out.append(one())
        self.take(end)
        return out

    def pair(self):
        name = self.take()
        self.take(":")
        return name, self.value()

    def value(self):
        word = self.next()
        if word == "{":
            return dict(self.many("{", "}", self.pair))
        if word == "[":
            return self.many("[", "]", self.value)
        self.at += 1
        if word == "$":
            return _Variable(self.take())
        if word[0] == '"' or word.lstrip("-").isdigit():
            try:
                return json.loads(word)
            except ValueError:
                raise Unknown(word) from None
        if not _NAME.fullmatch(word):
            raise Unknown(word)
        return WORDS.get(word, word)  # an enum's value is its name

    def declared(self):
        """A variable of the question: its name, and (whether it must be given, its default)."""
        self.take("$")
        name, depth = self.take(), 0
        self.take(":")
        while self.next() == "[":
            self.take("[")
            depth += 1
        self.take()
        needed = self.next() == "!" and bool(self.take("!"))
        for _ in range(depth):
            self.take("]")
            needed = self.next() == "!" and bool(self.take("!"))
        if self.next() != "=":
            return name, (needed, ())
        self.take("=")
        return name, (False, (self.value(),))

    def field(self):
        if self.next() == "...":
            self.take("...")
            return self.take()  # a fragment's name, a text until _spread puts its fields in
        name = self.take()
        arguments = dict(self.many("(", ")", self.pair)) if self.next() == "(" else {}
        for a in arguments:
            if a not in ARGUMENTS:
                raise Unknown(a)
        return Field(name, arguments, self.many("{", "}", self.field) if self.next() == "{" else ())

def _spread(fields, fragments):
    out = []
    for f in fields:
        if isinstance(f, Field):
            out.append(f._replace(tree=_spread(f.tree, fragments)))
        elif f in fragments:
            out += _spread(fragments[f], {k: v for k, v in fragments.items() if k != f})
        else:
            raise Unknown(f)
    names = [f.name for f in out]
    if len(set(names)) != len(names):  # GraphQL would merge the two
        raise Unknown(next(n for n in names if names.count(n) > 1))
    return tuple(out)

@functools.lru_cache(maxsize=None)
def _read(text):
    """(operation, declared variables, root Field) of a question's text, its variables still by name: read once in a process."""
    r = _Reader(text)
    operation, declared = "query", {}
    if r.next() != "{":
        operation = r.take()
        if operation not in ("query", "mutation"):
            raise Unknown(operation)
        if r.next() == "(":
            declared = dict(r.many("(", ")", r.declared))
    fields, fragments = r.many("{", "}", r.field), {}
    while r.at < len(r.words):
        r.take("fragment")
        name = r.take()
        r.take("on")
        r.take()
        fragments[name] = r.many("{", "}", r.field)
    fields = _spread(fields, fragments)
    if len(fields) != 1:
        raise Unknown(fields[1].name if fields else "}")
    return operation, declared, fields[0]

def parse(query, variables):
    """The Question a GraphQL text asks. A variable that is not given takes its default; without one, what it stands for is left out."""
    operation, declared, root = _read(query)
    given = {}
    for name, (needed, default) in declared.items():
        if name in (variables or {}):
            given[name] = variables[name]
        elif default:
            given[name] = default[0]
        if needed and given.get(name) is None:
            raise Unknown(f"${name}")

    def put(value):
        if isinstance(value, _Variable):
            if value.name not in declared:
                raise Unknown(f"${value.name}")
            return given.get(value.name)
        if isinstance(value, dict):
            return {k: put(v) for k, v in value.items() if not isinstance(v, _Variable) or v.name in given or v.name not in declared}
        return [put(v) for v in value] if isinstance(value, list) else value

    def filled(f):
        return Field(f.name, put(f.arguments), tuple(map(filled, f.tree)))
    return Question(operation, filled(root))


# ---------- a filter ----------
COMPARE = {"eq": lambda v, w: v == w, "in": lambda v, w: v in w, "nin": lambda v, w: v not in w, "eqIgnoreCase": lambda v, w: v.lower() == w.lower(),
           "contains": lambda v, w: w in v, "containsIgnoreCase": lambda v, w: w.lower() in v.lower()}

def _understood(f):
    """Raise for a comparator compose does not use, whatever the things to be filtered hold."""
    if not isinstance(f, dict):
        raise Unknown(f)
    for key, want in f.items():
        if key in ("and", "or"):
            if not isinstance(want, list) or not want:
                raise Unknown(key)
            for w in want:
                _understood(w)
        elif isinstance(want, dict):
            _understood(want)
        elif key not in COMPARE or want is None or (key in ("in", "nin")) != isinstance(want, list):
            raise Unknown(key)

def _one(thing, key, want):
    if key == "and":
        return all(_holds(thing, w) for w in want)
    if key == "or":
        return any(_holds(thing, w) for w in want)
    if isinstance(thing, list):
        if key != "some":
            raise Unknown(key)
        return any(_holds(x, want) for x in thing)
    if thing is None:
        return False
    if not isinstance(thing, dict):
        if key not in COMPARE:
            raise Unknown(key)
        return COMPARE[key](thing, want)
    if key not in thing:
        raise Unknown(key)
    value = thing[key]
    if key == "searchableContent" and set(want) == {"contains"}:
        # shortcut: every word asked for, in any case and order; Linear's own index also knows word forms, so ask Linear's search where that matters
        return all(w in (value or "").lower() for w in want["contains"].lower().split())
    if key == "id" and thing.get("identifier"):  # Linear's filter by id takes an issue's identifier too
        ours = lambda w: value if str(w).lower() == thing["identifier"].lower() else w
        want = {k: list(map(ours, w)) if isinstance(w, list) else ours(w) for k, w in want.items()}
    return _holds(value, want)

def _holds(thing, f):
    return all(_one(thing, key, want) for key, want in f.items())

def passes(thing, filter):
    """Whether `thing` passes a filter of Linear's. A thing is a dict under GraphQL's names, a connection in it a plain list, and what it
    does not have is None. None passes no comparator, `nin` included, as in Linear's database; a name the thing lacks altogether raises
    Unknown, since whether it passes cannot be said. No filter lets everything pass."""
    if filter is None:
        return True
    _understood(filter)
    return _holds(thing, filter)


# ---------- the answer ----------
_rests = collections.OrderedDict()  # cursor -> what comes after it: a list that changes between two pages neither skips nor repeats a thing

def _connection(f, page, field):
    after = f.arguments.get("after")
    if after is not None and after not in _rests:
        raise Unknown(after)
    things = _rests[after] if after is not None else page()
    if not isinstance(things, list):
        raise Unknown(f.name)
    first = f.arguments.get("first")
    size = PAGE if first is None else first
    now, rest, out = things[:size], things[size:], {}
    for part in f.tree:
        if part.name == "nodes":
            out["nodes"] = [shaped(part.tree, thing, field) for thing in now]
        elif part.name == "pageInfo":
            out["pageInfo"] = info = {}
            for p in part.tree:
                if p.name == "hasNextPage":
                    info[p.name] = bool(rest)
                elif p.name == "endCursor":
                    info[p.name] = cursor = os.urandom(8).hex() if now else None
                    if cursor:
                        _rests[cursor] = rest
                        if len(_rests) > CURSORS:
                            _rests.popitem(last=False)
                else:
                    raise Unknown(p.name)
        else:
            raise Unknown(part.name)
    return out

def shaped(tree, thing, field):
    """The answer to the selection `tree` of `thing`, a dict in the order asked. `field(thing, name, arguments)` gives each value: a plain
    one, None, another thing, or for a connection the whole list of its things, with the filter and the order in `arguments` applied, while
    `first` and `after` are honoured here. It raises Unknown for a field it does not have. A later page comes from the list as the first
    page found it, and `field` is not asked for it. The whole answer to a Question q is shaped((q.field,), None, field)."""
    out = {}
    for f in tree:
        if any(part.name in ("nodes", "pageInfo") for part in f.tree):
            out[f.name] = _connection(f, functools.partial(field, thing, f.name, f.arguments), field)
            continue
        value = field(thing, f.name, f.arguments)
        if isinstance(value, list) or (isinstance(value, dict) and not f.tree):  # GraphQL refuses a thing asked for without its fields
            raise Unknown(f.name)
        out[f.name] = shaped(f.tree, value, field) if f.tree and value is not None else value
    return out
