"""Speaking to Linear's server for agents (MCP, over HTTP). `call` and `tools` are the transport of a workspace that is signed in, in the
NEWEST form: one POST for each request, paced, renewed and repeated. `Server` is for the scripts (scripts/linear_*.py) alone: one token, no
repeats, the form of 2025-11-25 too, and nothing of a reply in an error beyond an HTTP status and a JSON-RPC code. No module on the way of a
pasted key imports this one."""
import http.client, itertools, json, re, sys, threading, time, urllib.error, urllib.request
import fc_core, fc_linearwait, fc_pace, fc_signin, fc_signlinear

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")  # the first is asked for, each is one compose can go on with
NEWEST = "2026-07-28"  # the form without a handshake, in which a tool is called
CLIENT = {"name": "compose", "version": "1"}
LIMIT = 8 * 1024 * 1024
SECONDS = 60  # for a whole answer
PAGES = 1000


class Trouble(RuntimeError):
    """A request got no result. The text goes on from "Linear ...", and `reason` says it in a word or two; `status` is the HTTP status and
    `code` the JSON-RPC code, as far as they came."""
    def __init__(self, text, reason, status=None, code=None):
        super().__init__(text)
        self.reason, self.status, self.code = reason, status, code


def _lost(status=None):
    return Trouble("gave no whole answer: the answer was lost", "lost", status)

def _long():
    return Trouble("gave an answer that is too long", "too long")

def _refusal(status, answer):
    error = answer.get("error") if isinstance(answer, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    code = code if type(code) is int else None
    return Trouble(f"refused the request (HTTP status {status}" + (f", code {code})" if code is not None else ")"),
                   "error with a null id" if isinstance(error, dict) and answer.get("id") is None else "refused", status, code)

def _message(text, id):
    """The answer to the request `id` when the JSON `text` is it, else None. An error without an id is one: the server could not read the request's."""
    out = json.loads(text)
    ours = isinstance(out, dict) and "method" not in out and (out.get("id") == id and "result" in out or out.get("id") in (id, None) and "error" in out)
    return out if ours else None

def newest(method, params, name=None):
    """(params, headers) of one request in the NEWEST form; `name` is the tool's when one is called."""
    meta = {"protocolVersion": NEWEST, "clientInfo": CLIENT, "clientCapabilities": {}}
    return {**params, "_meta": {"io.modelcontextprotocol/" + k: v for k, v in meta.items()}}, \
        {"MCP-Protocol-Version": NEWEST, "Mcp-Method": method, **({"Mcp-Name": name} if name else {})}

def _texts(result):
    blocks = result.get("content") if isinstance(result.get("content"), list) else []
    return [b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)]

def data(result):
    """The object a tool's result holds: its structuredContent, else its first text when that is one. Trouble when the tool failed, or gave none."""
    if result.get("isError"):
        raise Trouble("ran the tool, and it failed", "the tool failed")
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    try:
        out = json.loads(next(iter(_texts(result)), ""))
    except (ValueError, RecursionError):
        out = None
    if not isinstance(out, dict):
        raise Trouble("gave a tool's answer without data", "no object")
    return out

def _streamed(reply, id, came, limit):
    """The answer to the request `id` in an event stream, read no further than that; None when the stream ended without it."""
    # shortcut: lines end with \n or \r\n; a stream with the lone \r the standard also allows reads as lost, split on it when a server sends one
    data, size = [], 0
    while True:
        line = reply.readline(limit - size + 1)
        came["bytes"] = size = size + len(line)
        if size > limit:
            raise _long()
        text = (line[3:] if size == len(line) and line.startswith(b"\xef\xbb\xbf") else line).rstrip(b"\r\n")
        if text.startswith(b"data:"):
            data.append(text[6:] if text[5:6] == b" " else text[5:])
        elif not text:  # the end of an event, or of the stream
            try:
                found = _message(b"\n".join(data), id)
            except (ValueError, RecursionError):
                found = None
            if found or not line:
                return found
            data = []


class Server:
    """The server at `url`, spoken to with one Authorization value: start(), then request(), pages() or tools(), then close(). `until` is the
    time.monotonic() after which nothing more is asked or waited for."""
    def __init__(self, url, authorization):
        if not (url.startswith("https://") or fc_signin.LOCAL and url.startswith(fc_signin.LOCAL + "/")):
            raise ValueError("only https is spoken")
        self.url, self.authorization = url, authorization
        self.last, self.agreed = 0, {}  # the last request's id, and the version and session headers of every request after the handshake
        self.until, self.seconds = float("inf"), None  # `seconds` for a whole answer, when it is not SECONDS
        self.came = {}  # `status`, `headers` and `bytes` of the last reply, there as soon as they are, also when its answer is lost then
        self.said, self.end = {}, None  # the server's answer to the handshake, and why the last list of pages() ended

    def _ask(self, verb, body, headers, id, seconds):
        """(status, reply headers, answer) of one request; the answer is None for a message without an `id`."""
        out, came = [], {}
        self.came = came
        seconds = min(seconds, self.until - time.monotonic())
        if seconds <= 0:
            raise Trouble("was not asked further: the time for it was over", "out of time")
        def run():
            req = urllib.request.Request(self.url, data=body, method=verb, headers={
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "compose", "Authorization": self.authorization, **headers})
            try:
                try:
                    r = urllib.request.build_opener(fc_signin._NoRedirect).open(req, timeout=seconds)
                except urllib.error.HTTPError as e:
                    r = e
                with r:
                    came.update(status=r.code, headers=r.headers)
                    if r.code >= 300:
                        try:
                            text = r.read(LIMIT)
                            came["bytes"] = len(text)
                            answer = json.loads(text)
                        except Exception:  # noqa: BLE001  the status says it
                            answer = None
                    elif id is None:
                        answer = None
                    elif r.headers.get_content_type() == "text/event-stream":
                        answer = _streamed(r, id, came, LIMIT)
                    else:
                        text = r.read(LIMIT + 1)
                        came["bytes"] = len(text)
                        if len(text) > LIMIT:
                            raise _long()
                        try:
                            answer = _message(text, id) if text.strip() else None  # json.loads drops a byte order mark
                        except (ValueError, RecursionError):
                            raise Trouble("gave an answer that is not JSON", "not JSON", r.code) from None
                    out.append((r.code, r.headers, answer))
            except Trouble as e:
                out.append(e)
            except Exception:  # noqa: BLE001  its text may repeat a header
                out.append(_lost(came.get("status")))
        # in a thread: a socket's own timeout starts again with every byte
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(seconds)
        got = out[0] if out else _lost(came.get("status"))
        if isinstance(got, Trouble):
            raise got
        return got

    def exchange(self, method, params, headers, id=None):
        """(status, reply headers, answer) of one JSON-RPC message, whatever the status: the one place that sends one. Without `id` it is a notification."""
        message = {"jsonrpc": "2.0", **({} if id is None else {"id": id}), "method": method, **({} if params is None else {"params": params})}
        return self._ask("POST", json.dumps(message).encode(), headers, id, self.seconds or SECONDS)

    def request(self, method, params=None, headers=None):
        """The result of one request. `headers` stand in for those the handshake agreed on."""
        self.last += 1
        status, _, answer = self.exchange(method, params, self.agreed if headers is None else headers, self.last)
        if status >= 300 or answer and "error" in answer:
            raise _refusal(status, answer)
        if not answer:
            raise _lost(status)
        if not isinstance(answer["result"], dict):
            raise Trouble("gave an answer Compose cannot use", "not usable", status)
        return answer["result"]

    def start(self):
        """The handshake; what the server said of itself."""
        said = self.said = self.request("initialize", {"protocolVersion": VERSIONS[0], "capabilities": {}, "clientInfo": CLIENT}, {})
        session = self.came["headers"].get("Mcp-Session-Id")  # an empty one is none
        if said.get("protocolVersion") not in VERSIONS:
            raise Trouble("speaks a version Compose does not know", "unknown version")
        if session and not re.fullmatch(r"[!-~]+", session):
            raise Trouble("gave an answer Compose cannot use", "not usable")
        self.agreed = {"MCP-Protocol-Version": said["protocolVersion"], **({"Mcp-Session-Id": session} if session else {})}
        status, _, answer = self.exchange("notifications/initialized", None, self.agreed)
        if status >= 300:
            raise _refusal(status, answer)
        return said

    def pages(self, params=None, headers=None):
        """Each page of the server's list of tools as it comes, a dict whose `tools` are dicts; `end` then says why it was the last. `params` go with each request."""
        self.end, seen, sent = None, set(), params
        for _ in range(PAGES):
            page = self.request("tools/list", sent, headers)
            if not isinstance(page.get("tools"), list) or not all(isinstance(t, dict) for t in page["tools"]):
                raise Trouble("gave a list of tools Compose cannot use", "not usable")
            cursor = page.get("nextCursor", self)
            self.end = "no cursor" if cursor is self else "a null cursor" if cursor is None else \
                "a cursor that is no string" if not isinstance(cursor, str) else "a cursor seen before" if cursor in seen else None
            yield page
            if self.end:
                return
            seen.add(cursor)  # an empty one is a cursor too
            sent = {**(params or {}), "cursor": cursor}
        raise Trouble("gave a list of tools without an end", "too long")

    def tools(self):
        """Every tool the server lists, as it gave them, in its order."""
        return [t for page in self.pages() for t in page["tools"]]

    def result(self, tool, arguments):
        """What one call of a tool gave, as it came. It needs no handshake."""
        return self.request("tools/call", *newest("tools/call", {"name": tool, "arguments": arguments}, tool))

    def call(self, tool, arguments):
        """The object one call of a tool gave (data)."""
        return data(self.result(tool, arguments))

    def close(self):
        """End the session, as far as the server lets a client do that."""
        if "Mcp-Session-Id" in self.agreed:
            try:
                self._ask("DELETE", None, self.agreed, None, 5)
            except Trouble:
                pass
        self.agreed = {}


# ---------- the door of a workspace that is signed in ----------
PACE, SPACING = "linear-agent", 0.25  # its name in fc_pace, and the seconds between two requests from this Mac; its headers name no budget
READ_SECONDS = 20  # a read that is silent for so long is asked again; a write gets all the time left, so a slow one is not called lost
LIST_SECONDS = 30  # for every page of the list of tools
_ids = itertools.count(1)


class Refused(RuntimeError):
    """Linear did not do what `tool` was called for; `text` is what it said, 300 characters at most."""
    def __init__(self, tool, text):
        super().__init__(text or "Linear refused this and gave no reason")
        self.tool, self.text = tool, text

class Changed(RuntimeError):
    """Linear no longer has `tool`, or no longer takes an argument compose gives it."""
    def __init__(self, tool):
        super().__init__("Linear changed how its tools work, and this compose is older than that change. Update compose, or use a key meanwhile.")
        self.tool = tool

class _NotSent(ConnectionError):
    """The connection never opened, or opened too late: Linear got nothing it could run."""


def _words(text):
    """What a server said, as it may be shown: one line without a token, 300 characters at most."""
    text = text if isinstance(text, str) else ""
    return " ".join("".join(c if c.isprintable() else " " for c in fc_core.scrub(text)).split())[:300]

def _of_a_change(text):
    """Whether Linear refused a call for a tool or an argument it does not know. To confirm with the real server: its words are a guess."""
    return bool(re.search(r"\b(unknown|unrecogni[sz]ed|unexpected|additional) (tool|input|parameter|argument|key|field|propert)|unrecognized_keys|\btool\b.{0,80}\bnot found", text, re.I))

def _refused(tool, text):
    return Changed(tool) if _of_a_change(text) else Refused(tool, _words(text))

def _asks_a_person():
    return RuntimeError("Linear wants an answer from a person before it does this, so do this step in Linear.")

def _unanswered(why, write):
    """No answer, as fc_linearwait.answered repeats a read for it. A write's caller gets it, an OSError, as the ordinary API's gives one: it may have run."""
    return ConnectionError(f"Linear's answer to a write was lost ({why}). It may still have gone through, so read the issue before repeating it" if write else str(why))

def _post(authorization, message, headers, until, seconds):
    """(status, reply headers, answer) of one POST, the answer None when none came whole. ConnectionError when not even a status did,
    _NotSent when nothing left. Its body is asked for once the connection is open, and is not given after `until`: the caller is gone by then."""
    sent = []
    def body():
        if time.monotonic() >= until:
            raise TimeoutError("out of time")
        sent.append(True)
        yield data
    data = json.dumps(message).encode()
    req = urllib.request.Request(fc_signlinear.MCP, data=body(), method="POST", headers={
        "Content-Type": "application/json", "Content-Length": str(len(data)), "Accept": "application/json, text/event-stream", "User-Agent": "compose", **headers})
    req.add_unredirected_header("Authorization", authorization)
    try:
        try:
            r = urllib.request.build_opener(fc_signin._NoRedirect).open(req, timeout=max(0.001, min(seconds, until - time.monotonic())))
        except urllib.error.HTTPError as e:
            r = e
        with r:
            answer, kind = None, r.headers.get_content_type()
            try:
                if kind == "text/event-stream":
                    answer = _streamed(r, message["id"], {}, sys.maxsize - 1)  # the time is the only limit
                elif kind == "application/json":
                    answer = _message(r.read(), message["id"])
            except (OSError, ValueError, RecursionError, http.client.HTTPException):
                pass
            return r.code, r.headers, answer
    except (OSError, http.client.HTTPException) as e:
        raise (ConnectionError if sent else _NotSent)(_words(str(getattr(e, "reason", None) or e)) or type(e).__name__) from None
    except ValueError:  # http.client quotes a header it refuses
        raise RuntimeError("The Linear sign-in could not be sent, so sign in again.") from None

def _try(path, holder, method, params, tool, write, until, limited):
    """The result of one request. It is sent once more when Linear cannot have run it: after a refused token, with the renewed one, and
    a write whose connection never opened (a read has fc_linearwait's repeats for that)."""
    params, headers = newest(method, params, tool)
    refused, again = None, write
    while True:
        authorization = fc_signlinear.header(path, holder, refused)
        if not authorization.startswith("Bearer "):
            raise RuntimeError(f"Workspace {holder} uses a pasted Linear key now, so run the command again.")
        try:
            status, came, answer = _post(authorization, {"jsonrpc": "2.0", "id": next(_ids), "method": method, "params": params}, headers, until, float("inf") if write else READ_SECONDS)
        except _NotSent as e:
            if again:
                again = False
                continue
            if not write:
                raise
            raise RuntimeError(f"Linear could not be reached ({e}), so nothing was sent to it. Try again in a minute.") from None
        except ConnectionError as e:
            raise _unanswered(e, write) from None
        if status != 401:
            break
        if refused:
            raise RuntimeError("Linear refused this request with a sign-in that was just renewed, so the person signed in may not have access to this.")
        refused = authorization
    if status in (403, 429) and (came.get("cf-mitigated") == "challenge" or came.get("x-vercel-mitigated") in ("challenge", "deny")):
        raise RuntimeError("Linear's protection against bots stopped this request, so this network is blocked for now. Signing in again does not help: try another network, or later.")
    if status == 429:
        raise fc_linearwait.LinearRateLimited("Linear rate limit (HTTP 429)", fc_linearwait.rate_limit_wait(came, limited))
    if status == 403 and re.search(r'\berror="?insufficient_scope\b', " ".join(came.get_all("WWW-Authenticate") or ())):
        raise RuntimeError(f"The Linear sign-in of workspace {holder} lacks a right this needs, so sign in again and allow all it asks for: compose workspace connect {holder} --linear")
    if status >= 500:
        raise _unanswered(f"HTTP {status}", write)
    error = (answer or {}).get("error")
    if isinstance(error, dict):
        raise _asks_a_person() if error.get("code") == -32021 else _refused(tool, str(error.get("message") or ""))
    if status >= 300 or answer and "error" in answer:
        raise RuntimeError(f"Linear refused this request (HTTP status {status})" + (": the person signed in may not have access to this." if status == 403 else "."))
    if not answer:
        raise _unanswered("no whole answer came", write)
    return answer["result"]

def _asked(path, holder, method, params, tool, write, deadline, limit=fc_linearwait.CALL_SECONDS):
    """_try() in the turns, waits and repeats every call to Linear has."""
    return fc_linearwait.answered(lambda limited: _try(path, holder, method, params, tool, write, deadline, limited), write, deadline, PACE, lambda s, now: (0, SPACING), limit)

def call(path, holder, tool, arguments, write, deadline):
    """The object `tool` of Linear's server for agents answered, asked with the sign-in the workspace `holder` holds in the auth.json at
    `path`. `write` says that it changes something, and nothing is sent after `deadline` (time.monotonic()). It raises:
    fc_signlinear.SignInNeeded; fc_linearwait's LinearBusy, and LinearNoAnswer for a read; an OSError for a write that may have gone through;
    Refused and Changed; a RuntimeError with one sentence for the rest, a limit of time among them."""
    result = _asked(path, holder, "tools/call", {"name": tool, "arguments": arguments}, tool, write, deadline)
    if isinstance(result, dict):
        if result.get("resultType") == "input_required":
            raise _asks_a_person()
        failed = result.get("isError")
        try:
            out = data({**result, "isError": False})
        except Trouble:
            out = None
        if failed:
            message = (out or {}).get("message")
            raise _refused(tool, message if isinstance(message, str) else " ".join(_texts(result)))
        if out is not None:
            return out
    raise _unanswered("it holds nothing Compose can read", True) if write else RuntimeError("Linear gave an answer Compose cannot use.")


class _Listed(Server):
    """Server's reading of the pages, over requests that go through `ask`."""
    def __init__(self, ask):
        self.ask = ask

    def request(self, method, params=None, headers=None):
        return self.ask(method, params or {})

def tools(path, holder):
    """Every tool the server lists for `holder`'s sign-in, as it gave them, from every page. It raises what `call` does for a read, and Trouble for a list that is none."""
    deadline = time.monotonic() + LIST_SECONDS
    return _Listed(lambda method, params: _asked(path, holder, method, params, None, False, deadline, LIST_SECONDS)).tools()
