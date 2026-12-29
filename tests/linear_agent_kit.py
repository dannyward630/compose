"""Linear's server for agents, for tests: oauth_kit's sign-in, and tools/call in the form of 2026-07-28, which checks what it is sent against
the schemas of the real list. `use(test, ...)` sets it up with a workspace `acme` that is signed in."""
import json, re, tempfile, time
from pathlib import Path
from unittest import mock
import oauth_kit

TOOLS = {t["name"]: t for t in json.loads((Path(__file__).parent / "linear_agent" / "tools-2026-12-28.json").read_text())["tools"]}
KINDS = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None), "integer": int, "number": (int, float)}


def misfit(value, schema, root, at="input"):
    """Why `value` does not fit the JSON schema, or None: every word the real list's schemas use, but `format`, beside which a pattern stands."""
    if schema is True or schema is False:
        return None if schema else f"{at}: not allowed"
    fits = lambda s: not misfit(value, s, root, at)
    if "$ref" in schema and (why := misfit(value, root["$defs"][schema["$ref"].rsplit("/", 1)[1]], root, at)):
        return why
    kinds = schema.get("type", [])
    kinds = [kinds] if isinstance(kinds, str) else kinds
    if kinds and not any(isinstance(value, KINDS[k]) and (k == "boolean" or not isinstance(value, bool)) for k in kinds):
        return f"{at}: expected {' or '.join(kinds)}"
    if value not in schema.get("enum", [value]) or value != schema.get("const", value) or "not" in schema and fits(schema["not"]):
        return f"{at}: not one of the values allowed"
    if "anyOf" in schema and not any(map(fits, schema["anyOf"])) or "oneOf" in schema and sum(map(fits, schema["oneOf"])) != 1:
        return f"{at}: does not fit one of its forms"
    size, low, high = (len(value), "minLength", "maxLength") if isinstance(value, str) else (len(value), "minItems", "maxItems") if isinstance(value, list) \
        else (value, "minimum", "maximum") if isinstance(value, (int, float)) and not isinstance(value, bool) else (0, None, None)
    if size < schema.get(low, size) or size > schema.get(high, size) or low == "minimum" and size <= schema.get("exclusiveMinimum", size - 1):
        return f"{at}: too short, long, small or big"
    if isinstance(value, str) and not re.search(schema.get("pattern", ""), value):
        return f"{at}: is not written as it must be"
    inner = []
    if isinstance(value, dict):
        known, more = schema.get("properties", {}), schema.get("additionalProperties", True)
        inner = [f"{at}: Required '{k}'" for k in schema.get("required", []) if k not in value]
        inner += [f"{at}: Unrecognized key '{k}'" for k in value if k not in known and more is False]
        inner += [misfit(k, schema.get("propertyNames", True), root, f"{at}'s key") for k in value]
        inner += [misfit(v, known.get(k, more), root, f"{at}.{k}") for k, v in value.items() if k in known or more is not False]
    elif isinstance(value, list):
        first = schema.get("prefixItems", [])
        inner = [misfit(v, first[i] if i < len(first) else schema.get("items", True), root, f"{at}[{i}]") for i, v in enumerate(value)]
    return next((why for why in inner if why), None)


def _different(things):
    return [t for i, t in enumerate(things) if t not in things[:i]]

def _shape(value, words):
    """`value` without what varies from call to call: ids and texts that are no word of the schema become their kind, and a list its different things."""
    if isinstance(value, dict):
        return {k: v if k == "limit" else _fields(v) if k == "select" else [[kind, f] for kind, s in v.items() for f in _fields(s)] if k == "selectByType" else _shape(v, words)
                for k, v in value.items()}
    if isinstance(value, list):
        return _different([_shape(v, words) for v in value])
    if isinstance(value, str):
        return value if value in words else "an id" if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]{27}", value) else "a text"
    return value if value is None or isinstance(value, bool) else "a number"

def _fields(select):
    """The ways fields are selected; their names are not in the schemas."""
    return _different([{k: "fields" if k == "select" else "a number" if k == "offset" else v for k, v in how.items()} if isinstance(how, dict) else how for how in select.values()])

def words_of(schema):
    """Every value an enum or a const of the schema names."""
    if isinstance(schema, dict):
        return {w for w in [*schema.get("enum", ()), schema.get("const")] if isinstance(w, str)} | {w for v in schema.values() for w in words_of(v)}
    return {w for v in schema for w in words_of(v)} if isinstance(schema, list) else set()

def told(sent, examples, schema):
    """Whether `examples` (fc_lineartools.EXPECTED) tell of a call with the arguments `sent`: each argument is in one of them in the same shape,
    and each one it lacks is missing from one of them, which is how a newly required input is noticed."""
    words = words_of(schema)
    sent, examples = _shape(sent, words), [_shape(e, words) for e in examples]
    def among(name, value):
        have = [e[name] for e in examples if name in e]
        return all(v in [x for h in have if isinstance(h, list) for x in h] for v in value) and bool(have) if isinstance(value, list) else value in have
    return bool(examples) and all(among(k, v) for k, v in sent.items()) and all(any(k not in e for e in examples) for e in examples for k in e if k not in sent)


class Agent(oauth_kit.Kit):
    """`answers` is {tool: the object it answers, a whole result with `content` or `resultType`, a text (isError), or a function of the
    arguments that gives one}. `faults` is one for each coming request, None for none: "cut" (its stream ends inside the answer), "hang up",
    an HTTP status or (status, headers); `always` is one for every request after them. A tool whose answer is lost ran all the same, also
    before a 5xx: `ran` is every (tool, arguments) that did, and `at` when each request came. A real tool
    that is asked for and has no answer in `answers` fails the test. The rest is Kit's: `calls`, `slow`, `stream`, `live`, `refresh_answer`, `count`."""
    def __init__(self):
        super().__init__()
        self.answers, self.faults, self.always, self.ran, self.newest, self.at, self.unprepared = {}, [], None, [], True, [], []

    def result(self, name, arguments):
        got = self.answers[name]
        got = got(arguments) if callable(got) else got
        if isinstance(got, str):
            return {"isError": True, "content": [{"type": "text", "text": got}]}
        return got if "content" in got or "resultType" in got else {"structuredContent": got, "content": [{"type": "text", "text": "Done."}]}

    def mcp(self, method, headers, sent):
        self.at.append(time.monotonic())
        fault = self.faults.pop(0) if self.faults else self.always
        self.cut = method if fault == "cut" else None
        self.stream = self.stream or fault == "cut"
        status, more = fault if isinstance(fault, tuple) else (fault, {})
        if isinstance(status, int) and status < 500:
            return status, {"error": "refused"}, list(more.items())
        if method != "tools/call" or headers["Authorization"] not in self.live:
            out = super().mcp(method, headers, sent)
        else:
            name, arguments, self.tool = sent["params"]["name"], sent["params"]["arguments"], None
            if name not in TOOLS:
                self.tool = lambda *_: f"Unknown tool: {name}"
            elif name not in self.answers:
                self.unprepared.append(name)
                self.tool = lambda *_: f"the test prepared no answer of {name}"
            elif why := misfit(arguments, TOOLS[name]["inputSchema"], TOOLS[name]["inputSchema"]):
                self.tool = lambda *_: {"isError": True, "content": [{"type": "text", "text": f"Invalid arguments: {why}"}]}
            else:
                self.ran.append((name, arguments))
                self.tool = self.result
            out = super().mcp(method, headers, sent)
        return (None, None, ()) if fault == "hang up" else (status, None, list(more.items())) if isinstance(status, int) else out


def use(test, fc_auth, fc_signin, fc_signlinear):
    """(the Agent, the path of an auth.json in which `acme` holds a sign-in it takes) in place for `test`."""
    with mock.patch.object(oauth_kit, "Kit", Agent):
        kit, _ = oauth_kit.use(test, fc_signin)
    test.addCleanup(lambda: test.assertEqual(kit.unprepared, [], "the test prepared no answer of these tools"))
    path, got = Path(tempfile.mkdtemp()) / "auth.json", kit.tokens()[1]
    fc_auth.write_auth(path, {"oauth": {"acme": {"linear": {"client_id": "c", "redirect_uri": "r", "token_endpoint": kit.url + "/token",
                                                              "access": got["access_token"], "refresh": got["refresh_token"], "expires_at": int(time.time()) + 3600}}}})
    p = mock.patch.object(fc_signlinear, "MCP", kit.url + "/mcp"); p.start(); test.addCleanup(p.stop)
    return kit, path
