"""Speaking to one server for agents (MCP, over HTTP) in the form of 2025-11-25: a handshake, then one POST for each request. Nothing of a
request or a reply is logged or put in an error, beyond an HTTP status and a JSON-RPC code."""
import json, re, threading, time, urllib.error, urllib.request
import fc_signin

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

def data(result):
    """The object a tool's result holds: its structuredContent, else its first text when that is one. Trouble when the tool failed, or gave none."""
    if result.get("isError"):
        raise Trouble("ran the tool, and it failed", "the tool failed")
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    blocks = result.get("content") if isinstance(result.get("content"), list) else []
    text = next((b["text"] for b in blocks if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)), "")
    try:
        out = json.loads(text)
    except (ValueError, RecursionError):
        out = None
    if not isinstance(out, dict):
        raise Trouble("gave a tool's answer without data", "no object")
    return out

def _streamed(reply, id, came):
    """The answer to the request `id` in an event stream, read no further than that; None when the stream ended without it."""
    # shortcut: lines end with \n or \r\n; a stream with the lone \r the standard also allows reads as lost, split on it when a server sends one
    data, size = [], 0
    while True:
        line = reply.readline(LIMIT - size + 1)
        came["bytes"] = size = size + len(line)
        if size > LIMIT:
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
                        answer = _streamed(r, id, came)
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
