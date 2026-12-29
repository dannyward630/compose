"""Speaking to Linear's server for agents (MCP, over HTTP) in the form of 2026-07-28, in which one call is one POST: `call` and `tools` are the
transport of a workspace that is signed in, paced, renewed and repeated. No module on the way of a pasted key imports this one. The
scripts (scripts/linear_once.py) have a client of their own and share how an answer is read."""
import http.client, itertools, json, re, sys, threading, time, urllib.error, urllib.request
import fc_core, fc_linearwait, fc_pace, fc_signin, fc_signlinear

NEWEST = "2026-07-28"
CLIENT = {"name": "compose", "version": "1"}
PACE, SPACING = "linear-agent", 0.25  # its name in fc_pace, and the seconds between two requests from this Mac; its headers name no budget
CONNECT_SECONDS = 30  # for a connection to open, the name's lookup included
READ_SECONDS = 20  # a read that is silent for so long is asked again; a write gets all the time left, so a slow one is not called lost
LIST_SECONDS = 30  # for every page of the list of tools
LIST_TOOLS = 10_000
_ids = itertools.count(1)


# ---------- requests and answers ----------
class Trouble(RuntimeError):
    """A request got no result. The text goes on from "Linear ...", and `reason` says it in a word or two; `status` is the HTTP status and
    `code` the JSON-RPC code, as far as they came."""
    def __init__(self, text, reason, status=None, code=None):
        super().__init__(text)
        self.reason, self.status, self.code = reason, status, code


def answer_in(text, id, refused=False):
    """The answer to the request `id` when the JSON `text` is it, else None. An error without an id is one: the server could not read the
    request's. So is any error of a request that was `refused` by its HTTP status."""
    out = json.loads(text)
    ours = isinstance(out, dict) and "method" not in out and (out.get("id") == id and "result" in out or (refused or out.get("id") in (id, None)) and "error" in out)
    return out if ours else None

def newest(method, params, name=None):
    """(params, headers) of one request in the NEWEST form; `name` is the tool's when one is called."""
    meta = {"protocolVersion": NEWEST, "clientInfo": CLIENT, "clientCapabilities": {}}
    return {**params, "_meta": {"io.modelcontextprotocol/" + k: v for k, v in meta.items()}}, \
        {"MCP-Protocol-Version": NEWEST, "Mcp-Method": method, **({"Mcp-Name": name} if name else {})}

def _texts(result):
    blocks = result.get("content") if isinstance(result.get("content"), list) else []
    return [b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]

def _object(result):
    """The object in a tool's result: its structuredContent, else its first text when that is one, else None."""
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    try:
        out = json.loads(next(iter(_texts(result)), ""))
    except (ValueError, RecursionError):
        return None
    return out if isinstance(out, dict) else None

def data(result):
    """The object a tool's result holds (_object). Trouble when the tool failed, or gave none."""
    if result.get("isError"):
        raise Trouble("ran the tool, and it failed", "the tool failed")
    out = _object(result)
    if out is None:
        raise Trouble("gave a tool's answer without data", "no object")
    return out

def streamed(reply, read, silence=float("inf"), limit=sys.maxsize - 1, came=None):
    """What read(text) finds in an event of an event stream, read no further than that; None when the stream ended without it. TimeoutError
    when nothing but comments came for `silence` seconds, Trouble after `limit` bytes; `came` learns how many came."""
    # shortcut: lines end with \n or \r\n; a stream with the lone \r the standard also allows reads as lost, split on it when a server sends one
    data, size, heard = [], 0, time.monotonic()
    while True:
        line = reply.readline(limit - size + 1)
        size += len(line)
        if came is not None:
            came["bytes"] = size
        if size > limit:
            raise Trouble("gave an answer that is too long", "too long")
        text = (line[3:] if size == len(line) and line.startswith(b"\xef\xbb\xbf") else line).rstrip(b"\r\n")
        if text.startswith(b"data:"):
            heard = time.monotonic()
            data.append(text[6:] if text[5:6] == b" " else text[5:])
        elif time.monotonic() - heard > silence:
            raise TimeoutError("only comments came")
        elif not text:  # the end of an event, or of the stream
            try:
                found = read(b"\n".join(data))
            except (ValueError, RecursionError):
                found = None
            if found or not line:
                return found
            data = []


# ---------- one request of a workspace that is signed in ----------
class Refused(RuntimeError):
    """Linear did not do what `tool` was called for; `text` is what it said, 300 characters at most. `suspect`: it may be about the tool itself or
    its arguments, which only a look at tools() can tell."""
    def __init__(self, tool, text, suspect=False):
        super().__init__(text or "Linear refused this and gave no reason.")
        self.tool, self.text, self.suspect = tool, text, suspect

class _NotSent(ConnectionError):
    """The connection did not open: Linear got nothing it could run."""

class _Gate:
    """Whether a request's body leaves, decided once between the thread that sends it and whoever gives up on it: never after `until`
    (time.monotonic()), nor after close()."""
    def __init__(self, until):
        self.until, self.lock, self.decided, self.left, self.shut = until, threading.Lock(), threading.Event(), False, False
        self.open = threading.Event()  # the connection is, or will not be

    def leave(self):
        with self.lock:
            if self.shut or time.monotonic() >= self.until:
                raise TimeoutError("the connection did not open in time")
            self.left = True
        self.decided.set()

    def close(self):
        """Whether the body left; it will not from here on."""
        with self.lock:
            self.shut = True
            return self.left


def _words(text):
    """What a server said, as it may be shown: one line without a token, 300 characters at most."""
    text = text if isinstance(text, str) else ""
    return " ".join("".join(c if c.isprintable() else " " for c in fc_core.scrub(text)).split())[:300]

_THING = r"(?:tool|method|input|param(?:eter)?|argument|key|field|property|protocol version)s?"
_NONE = r"(?:not (?:found|exist|allowed|available|supported|permitted|defined|recogni[sz]ed)|no longer|unknown|unsupported)"
SUSPECT = re.compile(rf"\b(?:unknown|unrecogni[sz]ed|unexpected|unsupported|invalid|missing|additional|no such)[ _]{_THING}\b"
                     rf"|\binvalid selection\b|\bhas no field\b|\bunsupported filter field\b|\b{_THING}:? [\"'`]?[\w.-]*[\"'`]? ?(?:is |was |are |does |do |has been )?{_NONE}\b|\brequired\b|received undefined", re.I)

def _refusal(tool, text, code=None):
    """Refused, and whether to suspect the tool itself. Known of Linear's words: "Invalid selection: 'Issue' has no field 'x'", "Unsupported filter field $.x",
    and "Tool X not found" with the code -32602. The rest is a guess, so this is a suspicion."""
    return Refused(tool, _words(text), code in (-32601, -32602, -32022) or bool(SUSPECT.search(text)))

def _asks_a_person():
    return RuntimeError("Linear wants an answer from a person before it does this, so do this step in Linear.")

THINGS = {"CreateDocument": "project's documents", "UpdateDocument": "document", "UpdateProject": "project", "CreateIssueLabel": "team's labels"}  # what a person looks at after a lost write, else the issue

def _unanswered(why, write, tool=None):
    """No answer, as fc_linearwait.answered repeats a read for it. A write's caller gets it, an OSError, as the ordinary API's gives one: it may have run."""
    return ConnectionError(f"Linear's answer to a write was lost ({why}). It may still have gone through, so read the {THINGS.get(tool, 'issue')} before repeating it" if write else str(why))

def _unsent(why):
    """A write that certainly did not run: no OSError, which means that it may have."""
    return RuntimeError(f"{str(why).rstrip('.')}. Nothing was changed in Linear.")

LATE = "no answer came in time"

def _post(authorization, message, headers, gate, silence, before=None):
    """(status, reply headers, answer) of one POST, the answer None when none came whole. ConnectionError when not even a status did, _NotSent
    when the connection did not open in CONNECT_SECONDS. Its body is asked for once the connection is open, and `gate` lets it leave; `before()`
    runs right before that, and nothing leaves when it raises."""
    def body():
        gate.open.set()
        if before:
            before()
        gate.leave()
        yield data
    data = json.dumps(message).encode()
    req = urllib.request.Request(fc_signlinear.MCP, data=body(), method="POST", headers={
        "Content-Type": "application/json", "Content-Length": str(len(data)), "Accept": "application/json, text/event-stream", "User-Agent": "compose", **headers})
    req.add_unredirected_header("Authorization", authorization)

    def ask():
        try:
            r = urllib.request.build_opener(fc_signin._NoRedirect).open(req, timeout=max(0.001, min(silence, gate.until - time.monotonic())))
        except urllib.error.HTTPError as e:
            r = e
        with r:
            answer, kind = None, r.headers.get_content_type()
            read = lambda text: answer_in(text, message["id"], r.code >= 400)
            try:
                if kind == "text/event-stream":
                    answer = streamed(r, read, silence)  # the time is the only limit
                elif kind == "application/json":
                    answer = read(r.read())
            except (OSError, ValueError, RecursionError, http.client.HTTPException):
                pass
            return r.code, r.headers, answer
    box = []
    def run():
        try:
            box.append(ask())
        except BaseException as e:  # noqa: BLE001  looked at below
            box.append(e)
        finally:
            gate.open.set()
            gate.decided.set()
    # in a thread: the lookup of a name has no limit, and a connection has one for each address
    t = threading.Thread(target=run, daemon=True)
    t.start()
    gate.open.wait(max(0, min(CONNECT_SECONDS, gate.until - time.monotonic())))
    if gate.open.is_set():  # then only `before` takes time, as much as is left
        gate.decided.wait(max(0, gate.until - time.monotonic()))
    left = gate.close()
    if left:
        t.join(max(0, gate.until - time.monotonic()))
    got = box[0] if box else TimeoutError(LATE if left else "the connection did not open in time")
    if isinstance(got, tuple):
        return got
    if isinstance(got, (OSError, http.client.HTTPException)):
        raise (ConnectionError if left else _NotSent)(_words(str(getattr(got, "reason", None) or got)) or type(got).__name__) from None
    if isinstance(got, ValueError):  # http.client quotes a header it refuses
        raise RuntimeError("The Linear sign-in could not be sent, so sign in again.") from None
    raise got

def _turn(until):
    try:
        fc_pace.take(PACE, lambda s, now: (0, SPACING), until, "Linear")
    except RuntimeError as e:  # the wait is longer than the call may take: its text says how long
        raise fc_linearwait.LinearBusy(str(e)) from None

def _pause(headers, limited):
    """Seconds to wait after a 429: Retry-After when it is a number from 0 to MAX_WAIT, else the doubling pause."""
    try:
        said = float(headers.get("Retry-After") or "nan")
    except ValueError:
        said = float("nan")
    return max(1, said) if 0 <= said <= fc_linearwait.MAX_WAIT else fc_linearwait.rate_limit_wait({}, limited)

def _try(path, holder, method, params, tool, write, until, limited, gates, before=None):
    """The result of one request. It is sent once more, in a turn of its own, when Linear cannot have run it: after a refused token, with the renewed one, and
    a write whose connection never opened (a read has fc_linearwait's repeats for that). `gates` gets the _Gate of each."""
    params, headers = newest(method, params, tool)
    refused, again = None, write
    while True:
        _turn(until)  # first, so the sign-in is read after the wait: another command may have renewed it meanwhile
        try:
            authorization = fc_signlinear.header(path, holder, refused)
        except OSError as e:
            if not write:
                raise
            raise _unsent(e) from None
        if not authorization.startswith("Bearer "):
            raise RuntimeError(f"Workspace {holder} uses a pasted Linear key now, so run the command again.")
        gates.append(_Gate(until))
        try:
            status, came, answer = _post(authorization, {"jsonrpc": "2.0", "id": next(_ids), "method": method, "params": params}, headers, gates[-1], float("inf") if write else READ_SECONDS, before)
        except _NotSent as e:
            if again:
                again = False
                continue
            if not write:
                raise
            raise _unsent(f"Linear could not be reached ({e})") from None
        except ConnectionError as e:
            raise _unanswered(e, write, tool) from None
        if status in (401, 429):
            gates.clear()  # it did not run
        if status != 401:
            break
        if refused:
            raise fc_signlinear.TurnedAway("Linear refused this request with a sign-in that was just renewed, so the person signed in may not have access to this.")
        refused = authorization
    if status in (403, 429) and (came.get("cf-mitigated") == "challenge" or came.get("x-vercel-mitigated") in ("challenge", "deny")):
        raise RuntimeError("Linear's protection against bots stopped this request, so this network is blocked for now. Signing in again does not help: try another network, or later.")
    if status == 429:
        raise fc_linearwait.LinearRateLimited("Linear rate limit (HTTP 429)", _pause(came, limited))
    if status == 403 and re.search(r'\berror="?insufficient_scope\b', " ".join(came.get_all("WWW-Authenticate") or ())):
        raise RuntimeError(f"The Linear sign-in of workspace {holder} lacks a right this needs, so sign in again and allow all it asks for: compose workspace connect {holder} --linear")
    if status >= 500:
        raise _unanswered(f"HTTP {status}", write, tool)
    error = (answer or {}).get("error")
    if isinstance(error, dict):
        raise _asks_a_person() if error.get("code") == -32021 else _refusal(tool, str(error.get("message") or ""), error.get("code"))
    if status >= 300 or answer and "error" in answer:
        raise RuntimeError(f"Linear refused this request (HTTP status {status})" + (": the person signed in may not have access to this." if status == 403 else "."))
    if not answer:
        raise _unanswered("no whole answer came", write, tool)
    return answer["result"]

def _asked(path, holder, method, params, tool, write, deadline, limit=fc_linearwait.CALL_SECONDS, before=None):
    """_try() with the waits and repeats every call to Linear has; each request takes its turn right before it is sent."""
    gates = []
    def late():  # after the deadline, so no gate lets anything leave any more
        if not write:
            return fc_linearwait.LinearNoAnswer(f"{fc_linearwait.NO_ANSWER} within {limit}s")
        return _unanswered(LATE, True, tool) if any(g.close() for g in gates[-1:]) else _unsent("The time for this was over before Linear could be asked")
    return fc_linearwait.answered(lambda limited: _try(path, holder, method, params, tool, write, deadline, limited, gates, before), write, deadline, PACE, lambda: None, limit, late)


# ---------- what the door above uses ----------
def call(path, holder, tool, arguments, write, deadline, structured=False, before=None):
    """The object `tool` of Linear's server for agents answered, asked with the sign-in the workspace `holder` holds in the auth.json at
    `path`. `write` says that it changes something, and nothing is sent after `deadline` (time.monotonic()). It raises:
    fc_signlinear.SignInNeeded; fc_linearwait's LinearBusy, and LinearNoAnswer for a read; an OSError for a write that may have gone through,
    and never for one that did not; Refused; a RuntimeError with one sentence for the rest. `structured`: a text is never read as the object,
    since it may be what a person's file holds; the error for an answer with no object carries its parts as `content`.
    `before()` runs each time the request is about to leave, its turn taken and its connection open, in a thread of its own; a RuntimeError of
    it is raised here, and nothing was sent."""
    result = _asked(path, holder, "tools/call", {"name": tool, "arguments": arguments}, tool, write, deadline, max(1, round(deadline - time.monotonic())), before)
    if isinstance(result, dict):
        if result.get("resultType") == "input_required":
            raise _asks_a_person()
        out = _object(result)
        if result.get("isError"):
            message = (out or {}).get("message")
            raise _refusal(tool, message if isinstance(message, str) else " ".join(_texts(result)))
        if structured and not isinstance(result.get("structuredContent"), dict):
            out = None
        if out is not None:
            return out
    if write:
        raise _unanswered("it holds nothing Compose can read", True, tool)
    failed = RuntimeError("Linear gave an answer Compose cannot use.")
    failed.content = result.get("content") if isinstance(result, dict) else None
    raise failed

def tools(path, holder, seconds=None):
    """Every tool the server lists for `holder`'s sign-in, as it gave them, from every page, until there is no next one or it was seen before.
    It raises what `call` does for a read. With `seconds`, all of it takes no longer, each page is asked for once, and nothing is said on stderr."""
    deadline, found, seen, params = time.monotonic() + (seconds or LIST_SECONDS), [], set(), {}
    def once():
        try:
            return fc_linearwait.within(deadline - time.monotonic(), lambda: _try(path, holder, "tools/list", params, None, False, deadline, 0, []), seconds)
        except fc_linearwait.LinearRateLimited as e:
            fc_pace.hold(PACE, e.wait)
            raise
    while True:
        page = once() if seconds else _asked(path, holder, "tools/list", params, None, False, deadline, LIST_SECONDS)
        listed = page.get("tools") if isinstance(page, dict) else None
        if not isinstance(listed, list) or not all(isinstance(t, dict) for t in listed):
            raise RuntimeError("Linear gave a list of tools Compose cannot use.")
        found += listed
        cursor = page.get("nextCursor")
        if not isinstance(cursor, str) or cursor in seen or len(found) >= LIST_TOOLS:
            return found
        seen.add(cursor)  # an empty one is a cursor too
        params = {"cursor": cursor}
