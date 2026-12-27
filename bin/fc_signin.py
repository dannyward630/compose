"""Signing in to a service in the person's browser: the page is opened, its answer comes back to a listener on this Mac (PKCE, state),
and the caller's `finish` exchanges and stores it. Nothing of a request or a reply is logged or put in an error, beyond an HTTP
status and an `error` word."""
import base64, hashlib, http.client, http.server, ipaddress, json, re, secrets, socket, subprocess, sys, threading
import urllib.error, urllib.parse, urllib.request

PORT = 28417  # OpenBot's: a service that registers the return address finds the same one next time
BODY_LIMIT = 1024 * 1024
LOCAL = None  # tests set their stand-in's base address: the one place `request` takes without https and a public address


class NotConnected(RuntimeError):
    """The sign-in did not happen; the text is one plain sentence, fit to show a person."""


def command(do, path, workspace):
    """Run a service's connect or disconnect as a command: what went wrong is the last line on stderr, with exit 1."""
    try:
        do(path, workspace)
    except (NotConnected, OSError) as e:
        sys.exit(str(e))

def plain(text):
    """A name from a reply as it may be printed: no control or invisible characters, 80 characters at most."""
    if not isinstance(text, str):
        return ""
    return "".join(c if c.isprintable() else " " if c.isspace() else "" for c in text).strip()[:80]

def error_word(value):
    """An OAuth `error` as it may be shown, else ""."""
    return value if isinstance(value, str) and re.fullmatch(r"[a-z_]{1,40}", value) else ""

def open_page(url):
    """Open `url` in the person's browser: the one place that does. Tests replace it."""
    try:
        if not url.startswith("https://"):  # the address may come from a service's metadata, and `open` also starts apps and files
            raise ValueError
        subprocess.run(["/usr/bin/open", url], check=True, timeout=30, stdin=subprocess.DEVNULL, capture_output=True)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise NotConnected("The browser could not be opened, so nothing was changed.") from None


# ---------- the listener ----------
class _Turn:
    """One sign-in: what the browser's answer and the waiting command tell each other."""
    def __init__(self, state):
        self.state, self.query, self.saved, self.lock = state, None, False, threading.Lock()
        self.came, self.ended, self.answered = threading.Event(), threading.Event(), threading.Event()

    def take(self, query):
        """Whether `query` is the answer waited for; only the first one is."""
        state = query.get("state")
        mine = state is not None and secrets.compare_digest(state.encode(), self.state.encode())
        if not (mine and (query.get("code") or query.get("error")) or state is None and query.get("error")):  # OpenRouter's no has no state
            return False
        with self.lock:
            if self.query is not None:
                return False
            self.query = query
        self.came.set()
        return True


class _Page(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # a request holds the code

    def send_error(self, code, message=None, explain=None):  # http.server's own page repeats the request
        self.page(405 if code == 501 else code, "This is not the sign-in Compose is waiting for.")

    def page(self, status, text):
        body = f'<!doctype html><html lang="en"><meta charset="utf-8"><title>Compose</title><body style="font-family:system-ui;padding:2rem"><p>{text}</p></body></html>'.encode()
        self.send_response(status)
        for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                            ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer")):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        turn = self.server.turn
        path, _, query = self.path.partition("?")
        if self.headers.get("Host", "").partition(":")[0].lower() not in ("127.0.0.1", "localhost"):  # another site's name pointed at this Mac
            return self.send_error(403)
        if path != "/callback":
            return self.send_error(404)
        if not turn.take(dict(urllib.parse.parse_qsl(query, keep_blank_values=True))):
            return self.send_error(400)
        try:
            turn.ended.wait()
            if turn.saved:
                self.page(200, "Compose is signed in. You can close this page.")
            else:
                self.page(500, "The sign-in was not saved. Go back to Compose to see why. You can close this page.")
        finally:
            turn.answered.set()


class _Listener(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # a browser that hung up; the default prints a traceback


class _Listener6(_Listener):
    address_family = socket.AF_INET6


def _listen(turn):
    """The listeners of one port: 127.0.0.1, and ::1 when it can be had, since a browser may try it first for `localhost`."""
    try:
        servers = [_Listener(("127.0.0.1", PORT), _Page)]
    except OSError:
        servers = [_Listener(("127.0.0.1", 0), _Page)]
    try:
        servers.append(_Listener6(("::1", servers[0].server_address[1]), _Page))
    except OSError:
        pass
    for s in servers:
        s.turn = turn
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    return servers

def sign_in(service, address, finish, host="127.0.0.1", seconds=600):
    """What `finish(code, verifier, redirect_uri, query)` returns, called here once the person said yes at the page that
    `address(redirect_uri, state, challenge)` names. `finish` exchanges and stores; the browser's page waits for it and says how it
    went. `query` is the whole answer, as a dict. NotConnected when it was not allowed or not answered in time."""
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    turn = _Turn(state)
    servers = _listen(turn)
    try:
        redirect_uri = f"http://{host}:{servers[0].server_address[1]}/callback"
        open_page(address(redirect_uri, state, challenge))
        if not turn.came.wait(seconds):
            raise NotConnected(f"Nobody finished the sign-in to {service} in time, so nothing was changed.")
        if turn.query.get("error"):
            word = error_word(turn.query["error"])
            raise NotConnected(f"The sign-in to {service} was not allowed{f' ({word})' if word not in ('', 'access_denied') else ''}, so nothing was changed.")
        out = finish(turn.query["code"], verifier, redirect_uri, turn.query)
        turn.saved = True
        return out
    finally:
        turn.ended.set()
        if turn.query is not None:
            turn.answered.wait(1)  # the process may end right after this: the browser gets its page first
        for s in servers:
            s.shutdown()
            s.server_close()


# ---------- requests to a service ----------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # what is sent holds a code or a token: it goes nowhere else

def _allowed(url):
    """https to public addresses only: an endpoint read from a service's metadata must not reach into the person's network."""
    if LOCAL and url.startswith(LOCAL + "/"):
        return True
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return False
    if "https" in urllib.request.getproxies() and not urllib.request.proxy_bypass(parts.netloc):
        return True  # the proxy looks the name up, this Mac may not be able to
    found = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    return bool(found) and all(ipaddress.ip_address(f[4][0]).is_global for f in found)

def _ask(url, data, headers, seconds):
    try:
        if not _allowed(url):
            return None, {}
        try:
            r = urllib.request.build_opener(_NoRedirect).open(urllib.request.Request(url, data=data, headers=headers), timeout=seconds)
        except urllib.error.HTTPError as e:
            r = e
        with r:
            status, text = r.code, r.read(BODY_LIMIT + 1)
    except (OSError, ValueError, http.client.HTTPException):
        return None, {}
    if len(text) > BODY_LIMIT:
        return None, {}
    try:
        out = json.loads(text)
    except ValueError:
        out = None
    return status, out if isinstance(out, dict) else {}

def request(url, form=None, body=None, seconds=20, headers=None):
    """(HTTP status, the JSON object answered or {}) of a GET, or a POST of `form` or of `body` as JSON. (None, {}) when there was no
    whole answer within `seconds`, it was over BODY_LIMIT, or the address is not one to ask (_allowed)."""
    data = urllib.parse.urlencode(form).encode() if form is not None else json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json", "User-Agent": "compose", **({"Content-Type": "application/json"} if body is not None else {}), **(headers or {})}
    out = [(None, {})]
    # in a thread: a socket's own timeout starts again with every byte, and a name lookup has none
    t = threading.Thread(target=lambda: out.append(_ask(url, data, headers, seconds)), daemon=True)
    t.start()
    t.join(seconds)
    return out[-1]
