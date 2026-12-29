"""Whether the tools of Linear's server for agents are still as compose uses them: EXPECTED against the server's own list, looked at once a day by
one process, and what was found. No module on the way of a pasted key imports this one. fc_linearagent fills EXPECTED: import it before a look."""
import fcntl, hashlib, json, re, time
from pathlib import Path
import fc_auth, fc_linearmcp, fc_pace, fc_signlinear

CHANGED = "Linear changed how its tools work, and this compose is older than that change. Update compose, or use a key meanwhile."
LOOK_SECONDS = 5  # all the time a look may take in a command
DOCTOR_SECONDS = 20  # and in the doctor, whose report has 30
AGAIN = 600       # seconds until a look that failed, or one that found something, is made again
WEEK = 7 * 86400  # seconds the entry of another version of compose is kept
# the version of the whole second door: its files decide what is sent and what is altered
VERSION = hashlib.sha256(b"".join(p.read_bytes() for p in sorted(Path(__file__).parent.glob("fc_linear*.py")))).hexdigest()[:12]

EXPECTED = {}  # tool -> examples of the arguments compose calls it with, as it sends them: see expect()
ID, TEXT = "00000000-0000-4000-8000-000000000001", "A sentence as a person would write it."  # stand-ins in an example, for an id and for any other text that varies


class Changed(RuntimeError):
    """A tool compose needs is not as compose knows it, by a look at the server's own list or by an answer that lacks what was selected."""
    def __init__(self):
        super().__init__(CHANGED)


def expect(tool, *examples):
    """Add examples of calls of `tool`: real argument objects, with the real words, limits and names that go together, and ID or TEXT where the
    value varies. An input that is sent only sometimes is missing from one of them, or it would not be noticed when it becomes required."""
    EXPECTED.setdefault(tool, []).extend(examples)


# ---------- the comparison ----------
def altered(listed):
    """The tools of EXPECTED that the server's list lacks, or whose schema does not take every example. One whose schema is not understood is none."""
    tools = {t.get("name"): t for t in listed}
    def taken(tool):
        try:
            schema = tools[tool]["inputSchema"]
            return all(_fits(example, schema, schema) for example in EXPECTED[tool])
        except (KeyError, TypeError, ValueError, AttributeError, re.error, RecursionError):
            return True
    return [t for t in EXPECTED if t not in tools or not taken(t)]

KINDS = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None), "integer": int, "number": (int, float)}

def _fits(value, schema, root):
    """Whether `value` fits the JSON schema. Stricter than the standard in one thing: a name beside the known ones, about which the schema says
    nothing, does not fit, because the server would drop it without a word."""
    if isinstance(schema, bool):
        return schema
    fits = lambda s: _fits(value, s, root)
    if "$ref" in schema and not fits(root["$defs"][schema["$ref"].rsplit("/", 1)[1]]) or "not" in schema and fits(schema["not"]) \
            or any(word in schema and not any(map(fits, schema[word])) for word in ("anyOf", "oneOf")):
        return False
    kinds = schema.get("type", [])
    kinds = [kinds] if isinstance(kinds, str) else kinds
    if kinds and not any(isinstance(value, KINDS[k]) and (k == "boolean" or not isinstance(value, bool)) for k in kinds) \
            or value not in schema.get("enum", [value]) or value != schema.get("const", value):
        return False
    if isinstance(value, (str, list)):
        low, high = ("minLength", "maxLength") if isinstance(value, str) else ("minItems", "maxItems")
        if not schema.get(low, 0) <= len(value) <= schema.get(high, len(value)):
            return False
    elif isinstance(value, (int, float)) and (not schema.get("minimum", value) <= value <= schema.get("maximum", value) or value <= schema.get("exclusiveMinimum", value - 1)):
        return False
    if isinstance(value, str):
        return bool(re.search(schema.get("pattern", ""), value))
    if isinstance(value, list):
        first = schema.get("prefixItems", [])
        return all(_fits(v, first[i] if i < len(first) else schema.get("items", True), root) for i, v in enumerate(value))
    if isinstance(value, dict):
        known, more = schema.get("properties", {}), schema.get("additionalProperties")
        if more is None:
            more = not known or any(word in schema for word in ("$ref", "anyOf", "oneOf", "allOf"))  # these may know the name
        return set(schema.get("required", ())) <= set(value) and all(
            _fits(v, known.get(k, more), root) and _fits(k, schema.get("propertyNames", True), root) for k, v in value.items())
    return True


# ---------- the looks ----------
# What the last look found is kept beside auth.json, a file for each holder of a sign-in (fc_signlinear.tools_file): {VERSION: {"at": when, "altered":
# [tools], "failed": when a look last failed}}. Another version of compose on this Mac keeps its own entry, and an updated one starts without.
def _entries(path, holder):
    """The sound entries of the file; {} when it is missing or damaged."""
    sound = lambda e: isinstance(e, dict) and isinstance(e.get("altered"), list) and all(isinstance(e.get(k), (int, float)) and 0 <= e[k] < 1e11 for k in ("at", "failed"))
    try:
        found = json.loads(fc_signlinear.tools_file(path, holder).read_text())
    except (OSError, ValueError, RecursionError):
        return {}
    return {version: e for version, e in found.items() if sound(e)} if isinstance(found, dict) else {}

def kept(path, holder):
    return _entries(path, holder).get(VERSION) or {"at": 0, "altered": [], "failed": 0}

def keep(path, holder, **new):
    others = {version: e for version, e in _entries(path, holder).items() if abs(time.time() - max(e["at"], e["failed"])) < WEEK}
    fc_auth.write_auth(fc_signlinear.tools_file(path, holder), {**others, VERSION: {**kept(path, holder), **new}})

def _look(path, holder, seconds):
    """Ask for the list, compare it and keep what was found, or that it failed, which leaves what was found before as it is."""
    try:
        listed = fc_linearmcp.tools(path, holder, seconds)
        if not EXPECTED or not listed:
            raise RuntimeError("there is nothing to compare")
        new = {"at": time.time(), "altered": altered(listed), "failed": 0}
    except Exception:  # noqa: BLE001  no look stops a command
        new = {"failed": time.time()}
    keep(path, holder, **new)

def _recent(when):
    return 0 <= time.time() - when < AGAIN  # a time to come is no recent one: the clock went back

def _due(path, holder, anew=False):
    """Whether this day, by the Mac's clock, has had no look yet, or the last one found something and is AGAIN seconds old. One that failed is waited out, but not when `anew`."""
    last = kept(path, holder)
    if _recent(last["failed"]) and not anew:
        return False
    return not _recent(last["at"]) if last["altered"] else time.localtime(last["at"])[:3] != time.localtime()[:3]

def daily(path, holder, seconds=None, anew=False):
    """The look that is due, by one process while the others go on without waiting. Nothing it runs into reaches the caller. The doctor looks `anew`:
    also when one just failed, and after the one that is under way. All of it takes `seconds` at most, LOOK_SECONDS unless given."""
    until = time.monotonic() + (LOOK_SECONDS if seconds is None else seconds)
    if not _due(path, holder, anew):
        return
    try:
        held = fc_auth.held(fc_auth.read_auth(path), holder, "linear")
        if not held or held[:2] != ("link", holder) or not held[2].get("access") or holder in getattr(fc_signlinear, "UNSAVED", ()):
            return  # a key, or a sign-in that is still being made
        fc_pace.pace_dir().mkdir(parents=True, exist_ok=True)
        with open(fc_pace.pace_dir() / f"linear-tools-{holder}.lock", "a") as lock:
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if not anew or time.monotonic() >= until:
                        raise
                    time.sleep(0.05)
            if _due(path, holder, anew):
                _look(path, holder, until - time.monotonic())
    except Exception:  # noqa: BLE001  another process is at it, or a file cannot be read or written
        pass

def again(path, holder):
    """The look after a refusal that may be about the tool, unless one was made or failed in the last AGAIN seconds."""
    last = kept(path, holder)
    if not _recent(last["at"]) and not _recent(last["failed"]):
        try:
            _look(path, holder, LOOK_SECONDS)
        except OSError:  # the file cannot be written: the refusal is told as it is
            pass

def problem(path, holder):
    """The sentence for a person while a tool compose uses is altered, else None."""
    return CHANGED if kept(path, holder)["altered"] else None
