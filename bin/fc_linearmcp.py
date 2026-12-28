"""Speaking to one server for agents (MCP, over HTTP) in the form of 2025-11-25: a handshake, then one POST for each request. Nothing of a
request or a reply is logged or put in an error, beyond an HTTP status and a JSON-RPC code."""
import json, re, threading, urllib.error, urllib.request
import fc_signin

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")  # the first is asked for, each is one compose can go on with
CLIENT = {"name": "compose", "version": "1"}
LIMIT = 8 * 1024 * 1024
SECONDS = 60  # for a whole answer
PAGES = 1000


class Trouble(RuntimeError):
    """A request got no result. The text goes on from "Linear ..."; `status` is the HTTP status and `code` the JSON-RPC code, as far as they came."""
    def __init__(self, text, status=None, code=None):
        super().__init__(text)
        self.status, self.code = status, code


LOST = "gave no whole answer: the answer was lost"

def _refusal(status, answer):
    error = answer.get("error") if isinstance(answer, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    code = code if type(code) is int else None
    return Trouble(f"refused the request (HTTP status {status}" + (f", code {code})" if code is not None else ")"), status, code)

def _message(text, id):
    """The answer to the request `id` when `text` is it, else None."""
    try:
        out = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return out if isinstance(out, dict) and out.get("id") == id and "method" not in out and ("result" in out or "error" in out) else None

def _streamed(reply, id):
    """The answer to the request `id` in an event stream, read no further than that; None when the stream ended without it."""
    # shortcut: lines end with \n or \r\n; a stream with the lone \r the standard also allows reads as lost, split on it when a server sends one
    data, size = [], 0
    while True:
        line = reply.readline(LIMIT - size + 1)
        size += len(line)
        if size > LIMIT:
            raise Trouble("gave an answer that is too long")
        text = line.rstrip(b"\r\n")
        if text.startswith(b"data:"):
            data.append(text[6:] if text[5:6] == b" " else text[5:])
        elif not text:  # the end of an event, or of the stream
            found = _message(b"\n".join(data), id)
            if found or not line:
                return found
            data = []


class Server:
    """The server at `url`, spoken to with one Authorization value: start(), then request() or tools(), then close()."""
    def __init__(self, url, authorization):
        if not (url.startswith("https://") or fc_signin.LOCAL and url.startswith(fc_signin.LOCAL + "/")):
            raise ValueError("only https is spoken")
        self.url, self.authorization = url, authorization
        self.last, self.agreed = 0, {}  # the last request's id, and the version and session headers of every request after the handshake

    def _ask(self, verb, body, headers, id, seconds):
        """(status, reply headers, answer) of one request; the answer is None for a message without an `id`."""
        out = []
        def run():
            req = urllib.request.Request(self.url, data=body, method=verb, headers={
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "compose", "Authorization": self.authorization, **headers})
            try:
                try:
                    r = urllib.request.build_opener(fc_signin._NoRedirect).open(req, timeout=seconds)
                except urllib.error.HTTPError as e:
                    r = e
                with r:
                    if r.code >= 300:
                        try:
                            answer = json.loads(r.read(LIMIT))
                        except Exception:  # noqa: BLE001  the status says it
                            answer = None
                    elif id is None:
                        answer = None
                    elif r.headers.get_content_type() == "text/event-stream":
                        answer = _streamed(r, id)
                    else:
                        text = r.read(LIMIT + 1)
                        if len(text) > LIMIT:
                            raise Trouble("gave an answer that is too long")
                        answer = _message(text, id)
                    out.append((r.code, r.headers, answer))
            except Trouble as e:
                out.append(e)
            except Exception:  # noqa: BLE001  its text may repeat a header
                out.append(Trouble(LOST))
        # in a thread: a socket's own timeout starts again with every byte
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(seconds)
        got = out[0] if out else Trouble(LOST)
        if isinstance(got, Trouble):
            raise got
        return got

    def exchange(self, method, params, headers, id=None):
        """(status, reply headers, answer) of one JSON-RPC message, whatever the status: the one place that sends one. Without `id` it is a notification."""
        message = {"jsonrpc": "2.0", **({} if id is None else {"id": id}), "method": method, **({} if params is None else {"params": params})}
        return self._ask("POST", json.dumps(message).encode(), headers, id, SECONDS)

    def _result(self, method, params, headers):
        """(the result, the reply's headers) of one request."""
        self.last += 1
        status, came, answer = self.exchange(method, params, headers, self.last)
        if status >= 300 or answer and "error" in answer:
            raise _refusal(status, answer)
        if not answer:
            raise Trouble(LOST, status)
        if not isinstance(answer["result"], dict):
            raise Trouble("gave an answer Compose cannot use", status)
        return answer["result"], came

    def request(self, method, params=None, headers=None):
        """The result of one request. `headers` stand in for those the handshake agreed on."""
        return self._result(method, params, self.agreed if headers is None else headers)[0]

    def start(self):
        """The handshake; what the server said of itself."""
        said, came = self._result("initialize", {"protocolVersion": VERSIONS[0], "capabilities": {}, "clientInfo": CLIENT}, {})
        session = came.get("Mcp-Session-Id")
        if said.get("protocolVersion") not in VERSIONS or session is not None and not re.fullmatch(r"[!-~]+", session):
            raise Trouble("gave an answer Compose cannot use")
        self.agreed = {"MCP-Protocol-Version": said["protocolVersion"], **({"Mcp-Session-Id": session} if session else {})}
        status, _, answer = self.exchange("notifications/initialized", None, self.agreed)
        if status >= 300:
            raise _refusal(status, answer)
        return said

    def tools(self):
        """Every tool the server lists, as it gave them, in its order."""
        out, seen, params = [], set(), None
        for _ in range(PAGES):
            page = self.request("tools/list", params)
            if not isinstance(page.get("tools"), list) or not all(isinstance(t, dict) for t in page["tools"]):
                break
            out += page["tools"]
            cursor = page.get("nextCursor")
            if not isinstance(cursor, str) or cursor in seen:  # an empty one is a cursor too
                return out
            seen.add(cursor)
            params = {"cursor": cursor}
        raise Trouble("gave a list of tools Compose cannot use")

    def close(self):
        """End the session, as far as the server lets a client do that."""
        if "Mcp-Session-Id" in self.agreed:
            try:
                self._ask("DELETE", None, self.agreed, None, 5)
            except Trouble:
                pass
        self.agreed = {}
