"""What the scripts beside this one share: one sign-in to Linear in the browser, some reading with it, its end, and one file that is written
whatever fails once somebody signed in. The token is held in memory only, and nothing of the real ~/.compose is read: compose's modules are
imported in functions, once `main` made a throwaway home that stands in for it."""
import json, os, re, shutil, signal, string, sys, tempfile, threading, time, urllib.error, urllib.request
from pathlib import Path

PIECE = 24  # characters of a secret that are looked for on their own
LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)  # str.lower may change the length
BY_HAND = "end it by hand in Linear's settings, under Security & access, at the authorized applications"
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")  # of the form with a handshake: the first is asked for, each is one a script can go on with
LIMIT = 8 * 1024 * 1024
SECONDS = 60  # for a whole answer
PAGES = 1000
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)


def stop(*_):
    ignore()
    raise KeyboardInterrupt

def ignore():
    """From here on nothing cuts the cleaning up short; each step of it has a time limit of its own."""
    for s in SIGNALS:
        signal.signal(s, signal.SIG_IGN)

class Job:
    """One script's part: `opening` is said before the browser opens and `closing` after the file, `seconds` are for all of `read`, and
    `out` is what the file says, with `whole` for whether everything was done."""
    opening = closing = ""
    seconds = 90

    def __init__(self):
        self.out, self.server, self.whole = {"complete": False, "failed": None, "server": {}}, None, False

    def allowed(self, method, params):
        """Whether a request may be sent."""
        raise NotImplementedError

    def read(self):
        """Fill `out` from `server`, a step at a time: a signal may end it anywhere."""
        raise NotImplementedError

    def text(self):
        """The file's JSON, once nothing more is read."""
        return json.dumps(self.out, indent=2) + "\n"

    def said(self, target):
        """The line that names the file and what is in it, or not."""
        raise NotImplementedError


def lost(status=None):
    import fc_linearmcp
    return fc_linearmcp.Trouble("gave no whole answer: the answer was lost", "lost", status)

def refusal(status, answer):
    import fc_linearmcp
    error = answer.get("error") if isinstance(answer, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    code = code if type(code) is int else None
    return fc_linearmcp.Trouble(f"refused the request (HTTP status {status}" + (f", code {code})" if code is not None else ")"),
                                "error with a null id" if isinstance(error, dict) and answer.get("id") is None else "refused", status, code)

class Server:
    """The server at `url`, spoken to with one Authorization value: start(), then request(), pages() or tools(), then close(). `until` is the
    time.monotonic() after which nothing more is asked or waited for."""
    def __init__(self, url, authorization):
        import fc_signin
        if not (url.startswith("https://") or fc_signin.LOCAL and url.startswith(fc_signin.LOCAL + "/")):
            raise ValueError("only https is spoken")
        self.url, self.authorization = url, authorization
        self.last, self.agreed = 0, {}  # the last request's id, and the version and session headers of every request after the handshake
        self.until, self.seconds = float("inf"), None  # `seconds` for a whole answer, when it is not SECONDS
        self.came = {}  # `status`, `headers` and `bytes` of the last reply, there as soon as they are, also when its answer is lost then
        self.said, self.end = {}, None  # the server's answer to the handshake, and why the last list of pages() ended

    def _ask(self, verb, body, headers, id, seconds):
        """(status, reply headers, answer) of one request; the answer is None for a message without an `id`."""
        import fc_linearmcp, fc_signin
        out, came = [], {}
        self.came = came
        seconds = min(seconds, self.until - time.monotonic())
        if seconds <= 0:
            raise fc_linearmcp.Trouble("was not asked further: the time for it was over", "out of time")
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
                        answer = fc_linearmcp.streamed(r, lambda text: fc_linearmcp.answer_in(text, id), limit=LIMIT, came=came)
                    else:
                        text = r.read(LIMIT + 1)
                        came["bytes"] = len(text)
                        if len(text) > LIMIT:
                            raise fc_linearmcp.Trouble("gave an answer that is too long", "too long")
                        try:
                            answer = fc_linearmcp.answer_in(text, id) if text.strip() else None  # json.loads drops a byte order mark
                        except (ValueError, RecursionError):
                            raise fc_linearmcp.Trouble("gave an answer that is not JSON", "not JSON", r.code) from None
                    out.append((r.code, r.headers, answer))
            except fc_linearmcp.Trouble as e:
                out.append(e)
            except Exception:  # noqa: BLE001  its text may repeat a header
                out.append(lost(came.get("status")))
        # in a thread: a socket's own timeout starts again with every byte
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(seconds)
        got = out[0] if out else lost(came.get("status"))
        if isinstance(got, fc_linearmcp.Trouble):
            raise got
        return got

    def exchange(self, method, params, headers, id=None):
        """(status, reply headers, answer) of one JSON-RPC message, whatever the status: the one place that sends one. Without `id` it is a notification."""
        message = {"jsonrpc": "2.0", **({} if id is None else {"id": id}), "method": method, **({} if params is None else {"params": params})}
        return self._ask("POST", json.dumps(message).encode(), headers, id, self.seconds or SECONDS)

    def request(self, method, params=None, headers=None):
        """The result of one request. `headers` stand in for those the handshake agreed on."""
        import fc_linearmcp
        self.last += 1
        status, _, answer = self.exchange(method, params, self.agreed if headers is None else headers, self.last)
        if status >= 300 or answer and "error" in answer:
            raise refusal(status, answer)
        if not answer:
            raise lost(status)
        if not isinstance(answer["result"], dict):
            raise fc_linearmcp.Trouble("gave an answer Compose cannot use", "not usable", status)
        return answer["result"]

    def start(self):
        """The handshake; what the server said of itself."""
        import fc_linearmcp
        said = self.said = self.request("initialize", {"protocolVersion": VERSIONS[0], "capabilities": {}, "clientInfo": fc_linearmcp.CLIENT}, {})
        session = self.came["headers"].get("Mcp-Session-Id")  # an empty one is none
        if said.get("protocolVersion") not in VERSIONS:
            raise fc_linearmcp.Trouble("speaks a version Compose does not know", "unknown version")
        if session and not re.fullmatch(r"[!-~]+", session):
            raise fc_linearmcp.Trouble("gave an answer Compose cannot use", "not usable")
        self.agreed = {"MCP-Protocol-Version": said["protocolVersion"], **({"Mcp-Session-Id": session} if session else {})}
        status, _, answer = self.exchange("notifications/initialized", None, self.agreed)
        if status >= 300:
            raise refusal(status, answer)
        return said

    def pages(self, params=None, headers=None):
        """Each page of the server's list of tools as it comes, a dict whose `tools` are dicts; `end` then says why it was the last. `params` go with each request."""
        import fc_linearmcp
        self.end, seen, sent = None, set(), params
        for _ in range(PAGES):
            page = self.request("tools/list", sent, headers)
            if not isinstance(page.get("tools"), list) or not all(isinstance(t, dict) for t in page["tools"]):
                raise fc_linearmcp.Trouble("gave a list of tools Compose cannot use", "not usable")
            cursor = page.get("nextCursor", self)
            self.end = "no cursor" if cursor is self else "a null cursor" if cursor is None else \
                "a cursor that is no string" if not isinstance(cursor, str) else "a cursor seen before" if cursor in seen else None
            yield page
            if self.end:
                return
            seen.add(cursor)  # an empty one is a cursor too
            sent = {**(params or {}), "cursor": cursor}
        raise fc_linearmcp.Trouble("gave a list of tools without an end", "too long")

    def tools(self):
        """Every tool the server lists, as it gave them, in its order."""
        return [t for page in self.pages() for t in page["tools"]]

    def result(self, tool, arguments):
        """What one call of a tool gave, as it came. It needs no handshake."""
        import fc_linearmcp
        return self.request("tools/call", *fc_linearmcp.newest("tools/call", {"name": tool, "arguments": arguments}, tool))

    def call(self, tool, arguments):
        """The object one call of a tool gave (data)."""
        import fc_linearmcp
        return fc_linearmcp.data(self.result(tool, arguments))

    def close(self):
        """End the session, as far as the server lets a client do that."""
        import fc_linearmcp
        if "Mcp-Session-Id" in self.agreed:
            try:
                self._ask("DELETE", None, self.agreed, None, 5)
            except fc_linearmcp.Trouble:
                pass
        self.agreed = {}

def reader(authorization, secrets, allowed, seconds):
    """Linear's server for agents, which is sent only what `allowed(method, params)` lets through, for `seconds` from now. `notes` has one entry for
    each request, `limits` the headers about limits, `now` those of the last reply, `answer` its JSON; the session's id goes to `secrets`."""
    import fc_signin, fc_signlinear

    class Reader(Server):
        def __init__(self):
            super().__init__(fc_signlinear.MCP, authorization)
            self.notes, self.limits, self.now, self.answer, self.until = [], {}, {}, None, time.monotonic() + seconds

        def exchange(self, method, params, headers, id=None):
            if not allowed(method, params):
                raise ValueError("this script sends no such thing")
            note, start, self.answer, self.came = {"method": method}, time.monotonic(), None, {}
            self.notes.append(note)
            try:
                out = super().exchange(method, params, headers, id)
                self.answer = out[2]
                return out
            finally:
                note["milliseconds"] = round((time.monotonic() - start) * 1000)
                self.look(note, self.answer)

        def look(self, note, answer):
            """Put in `note` what came of a request, also when its answer was lost."""
            came = self.came.get("headers") or {}
            secrets.add(came.get("Mcp-Session-Id"))
            note.update(status=self.came.get("status"), content_type=came.get_content_type() if came.get("Content-Type") else None,
                        content_encoding=fc_signin.plain(came.get("Content-Encoding")) or None)
            self.now = {n.lower(): fc_signin.plain(v) for n, v in came.items() if re.search("(^|[-_])rate|limit", n, re.I)}
            self.limits.update(self.now)
            word = re.search(r'\berror="?([a-z_]{1,40})\b', came.get("WWW-Authenticate") or "")
            data = ((answer or {}).get("error") or {}) if isinstance(answer, dict) else {}
            data = data.get("data") if isinstance(data, dict) else None
            versions = [v for of in data.values() if isinstance(of, list) for v in of if isinstance(v, str) and re.fullmatch(r"[\d-]{10}", v)] if isinstance(data, dict) else []
            note.update({k: v for k, v in (("retry_after", fc_signin.plain(came.get("Retry-After"))), ("cf_mitigated", came.get("cf-mitigated") is not None),
                                           ("auth_error", word and word[1]), ("supported_versions", versions)) if v})

        def fault(self, e):
            """What the file says of the step that `e` ended."""
            note = self.notes[-1] if self.notes else {}
            reason = "stopped" if isinstance(e, KeyboardInterrupt) else getattr(e, "reason", type(e).__name__)
            return {**{k: note.get(k) for k in ("method", "status")}, "code": getattr(e, "code", None), **{k: note.get(k) for k in ("content_type", "content_encoding")},
                    "reason": reason, **({"version": fc_signin.plain(self.said.get("protocolVersion"))} if reason == "unknown version" else {})}
    return Reader()

def revoke(record):
    """{kind of token: the status Linear answered its end with}, 5 seconds each."""
    import fc_signin
    return {kind: fc_signin.request(record["revocation_endpoint"], form={"token": record[kind], "token_type_hint": kind + "_token", "client_id": record["client_id"]}, seconds=5)[0]
            for kind in ("refresh", "access") if record.get(kind) and record.get("revocation_endpoint")}

def signed_in(home, records, secrets, seen):
    """Sign in in the browser: the record goes to `records`, every value that must not be shown to `secrets`, and to `seen` whether the code
    was `used`, the `scope` granted, and the statuses when fc_signlinear itself `revoked` the sign-in."""
    import fc_signin, fc_signlinear
    sign_in, open_page, ask = ours = fc_signin.sign_in, fc_signin.open_page, fc_signin.request

    def watched(service, address, finish):
        def noted(code, verifier, *rest):
            secrets.update((code, verifier))
            return finish(code, verifier, *rest)
        return sign_in(service, address, noted)

    def opened(url):  # a browser that `open` starts gets this environment: with the throwaway home it would start as a new one
        away = {k: os.environ.pop(k) for k in ("HOME", "COMPOSE_CONFIG")}
        os.environ.update({"HOME": home} if home else {})
        try:
            open_page(url)
        finally:
            os.environ.update(away)

    def request(url, form=None, **kw):
        exchange = form is not None and "code" in form
        seen["used"] = seen["used"] or exchange
        status, out = ask(url, form=form, **kw)
        if exchange:
            seen["scope"] = fc_signin.plain(out.get("scope"))
        elif form is not None and "token_type_hint" in form:
            seen["revoked"][form["token_type_hint"]] = status
        return status, out

    def keep(record):
        secrets.update(record.get(k) for k in ("access", "refresh", "client_id"))
        records.append(record)

    fc_signin.sign_in, fc_signin.open_page, fc_signin.request = watched, opened, request
    try:
        fc_signlinear.sign_in("linear-tools", keep)
    finally:
        fc_signin.sign_in, fc_signin.open_page, fc_signin.request = ours

LITERAL = r'"(?:[^"\\]|\\.)*"'  # a JSON string

def cut(value, spans):
    """(`value` with <removed> for every span (from, to) in it, how many places that made)."""
    out, end, count = "", 0, 0
    for a, b in sorted(spans):
        if a >= end:
            out += value[end:a] + "<removed>"
            count += 1
        end = max(end, b)
    return out + value[end:], count

def removed(text, secrets):
    """(the JSON `text` with what was found of `secrets` as <removed>, how many places that were). Looked for: each value of 8 characters and more,
    in either case, and of a long one every piece of PIECE characters and more. A value that is written in another way is not found."""
    pieces = {s[i:i + PIECE] for s in (s.translate(LOWER) for s in secrets if s and len(s) >= 8) for i in range(max(1, len(s) - PIECE + 1))}
    count = 0

    def clean(literal):
        nonlocal count
        value = json.loads(literal[0])
        low, spans = value.translate(LOWER), []
        for piece in pieces:
            at = low.find(piece)
            while at >= 0:
                spans.append((at, at + len(piece)))
                at = low.find(piece, at + 1)
        if not spans:
            return literal[0]
        value, n = cut(value, spans)
        count += n
        return json.dumps(value)
    return re.sub(LITERAL, clean, text), count

def write(target, text):
    """`target` as a whole or not at all, for its owner only."""
    fd, temp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(temp, target)
    except BaseException:
        os.unlink(temp)
        raise

def ended_line(statuses):
    """What to say of a sign-in whose end was answered with `statuses`: nothing when Linear confirmed it."""
    return "" if statuses and set(statuses.values()) == {200} else f"Linear did not confirm that this sign-in has ended: {BY_HAND}."

def work(target, home, job):
    """Sign in, read, revoke, and only then write."""
    import fc_signin
    records, secrets, out = [], set(), job.out
    seen = {"used": False, "scope": "", "revoked": {}}
    print(job.opening, flush=True)
    try:
        try:
            signed_in(home, records, secrets, seen)
            job.server = reader("Bearer " + records[0]["access"], secrets, job.allowed, job.seconds)
            job.read()
        finally:
            try:
                ignore()
            finally:  # also when a signal came just before it
                if records:
                    seen["revoked"] = revoke(records[0])
    except (KeyboardInterrupt, Exception) as e:  # noqa: BLE001  a traceback could show a value
        stopped = isinstance(e, KeyboardInterrupt)
        if not records:
            unsure = f" If you had already allowed Compose in the browser, {BY_HAND}." if stopped else \
                " " + ended_line(seen["revoked"]) if seen["used"] else ""
            sys.exit(("Stopped, so no file was written." if stopped else str(e) if isinstance(e, fc_signin.NotConnected)
                      else f"This did not work ({type(e).__name__}), so no file was written.") + unsure.rstrip())
        out["failed"] = out["failed"] or (job.server.fault(e) if job.server else {"method": None, "reason": "stopped" if stopped else type(e).__name__})
    out["server"].update(scope=seen["scope"], revocation=seen["revoked"], limit_headers=job.server.limits if job.server else {})
    text, count = removed(job.text(), secrets)
    said = f" {count} parts of the sign-in in it were replaced by <removed>." if count else ""
    unsure = ended_line(seen["revoked"])
    said += "\n" + unsure if unsure else ""
    try:  # before anything is printed: the terminal may be gone
        write(target, text)
    except OSError:
        print(text, flush=True)
        sys.exit(f"{target} could not be written, so what it would hold is printed above.{said}")
    print(job.said(target) + said)
    print(job.closing)

def main(target, job):
    """Run `job` and write the file `target`; exit 1 when it is not whole."""
    target = Path(target).absolute()
    try:
        with tempfile.TemporaryFile(dir=target.parent):
            pass
        if target.is_dir():
            raise IsADirectoryError
    except OSError:
        sys.exit(f"{target} cannot be written, so nothing was asked of Linear.")
    home, temp = os.environ.get("HOME"), None
    try:
        for s in SIGNALS:
            signal.signal(s, stop)
        temp = tempfile.mkdtemp(prefix="linear-tools-")
        for name in [n for n in os.environ if re.search("KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH|CONFIG_CONTENT", n, re.I)]:
            del os.environ[name]
        os.environ.update(HOME=temp, COMPOSE_CONFIG=str(Path(temp, ".compose", "config.json")))
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
        work(target, home, job)
    except KeyboardInterrupt:
        sys.exit("Stopped, so no file was written.")
    except Exception as e:  # noqa: BLE001  a traceback could show a value
        sys.exit(f"This did not work ({type(e).__name__}), so no file was written.")
    finally:
        try:
            ignore()
        finally:
            if temp:
                shutil.rmtree(temp, ignore_errors=True)
    if not job.whole:
        sys.exit(1)
