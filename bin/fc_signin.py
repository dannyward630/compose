"""Signing in to a service in the person's browser: the page is opened, its answer comes back to a listener on this Mac (PKCE, state),
and the caller's `finish` exchanges and stores it. Nothing of a request or a reply is logged or put in an error, beyond an HTTP
status and an `error` word."""
import base64, contextlib, hashlib, html, http.client, http.server, ipaddress, json, re, secrets, signal, socket, subprocess, threading
import urllib.error, urllib.parse, urllib.request
from pathlib import Path
import fc_auth, fc_core

PORT = 28417  # OpenBot's: a service that registers the return address finds the same one next time
BODY_LIMIT = 1024 * 1024
LOCAL = None  # tests set their stand-in's base address: the one place `request` takes without https and a public address


class NotConnected(RuntimeError):
    """The sign-in did not happen; the text is one plain sentence, fit to show a person."""


def drop_copies(path, own):
    """Delete the copies compose writes beside the auth.json at `path` for OpenCode (fc_config.key_file), openrouter.key and
    <provider>.key, alone or after a picked workspace's name and a dot, that hold a key of `own`, one workspace's {kind: key}. A copy another workspace needs too is written again on its next
    use. NotConnected when that cannot be told or done: call it before anything is changed."""
    names = ((re.fullmatch(r"openrouter|provider:([a-z0-9][a-z0-9_-]*)", kind), key) for kind, key in own.items())  # a provider name apply_config takes: no path
    names = [(f"{m[1] or 'openrouter'}.key", key) for m, key in names if m and key]
    copies = [(f, key) for name, key in names for f in (Path(path).with_name(name), *Path(path).parent.glob(f"*.{name}"))]  # any workspace's: one without a key uses the default's
    try:
        held = []
        for copy, key in copies:  # every one is read before the first is deleted
            if copy.is_file() and copy.read_bytes() == key.encode():
                held.append(copy)
        for copy in held:
            copy.unlink()
    except OSError:
        raise NotConnected(f"Compose could not read or delete {fc_core.tilde(copy)}, its copy of a key, so no saved key was changed. Check that the file is yours.") from None

def remove_key(path, workspace, kind, service):
    """Remove the key `workspace` itself holds from the auth.json at `path`, and print one line; whether that key came from a browser
    sign-in. NotConnected, with nothing changed, when it holds none."""
    with fc_auth.change(path) as auth:
        own = auth.get("workspaces", {}).get(workspace, {})
        if not own.get(kind):
            if own.get(kind) is None and fc_auth.held(auth, workspace, kind):  # an empty key of its own keeps the default's out
                raise NotConnected(f"Workspace {workspace} has no {service} key of its own and uses the default workspace's, so nothing was changed.")
            raise NotConnected(f"Workspace {workspace} has no {service} key, so nothing was changed.")
        drop_copies(path, {kind: own[kind]})
        made = fc_auth.browser_key(auth, workspace, kind) == workspace
        del own[kind]
        auth.get("oauth", {}).get(workspace, {}).pop(kind, None)
        left = fc_auth.held(auth, workspace, kind)
    print(f"Removed the {service} key of workspace {workspace}." + (f" It uses the default workspace's {service} connection from now on." if left and left[1] != workspace else ""))
    return made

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


class Stop:
    """Ctrl-C, a SIGTERM (the app's Cancel) or a SIGHUP while somebody signs in. The first one ends it with an exception, so that what was not
    stored is cleaned up on the way out, and later ones change nothing. While `held` one only waits: it counts at the next `with`, or never when
    the sign-in was stored by then. `with` lets one in for its block, and holds again before the block's end is acted on."""
    SIGNALS = signal.SIGINT, signal.SIGTERM, signal.SIGHUP

    def __init__(self):
        self.held, self.came = False, None

    def __call__(self, sig, frame=None):
        if self.held:
            self.came = self.came or sig
            return
        self.held = True
        raise KeyboardInterrupt if sig == signal.SIGINT else SystemExit(128 + sig)

    def __enter__(self):
        self.held = False
        if self.came:
            self(self.came)

    def __exit__(self, *raised):
        self.held = True

@contextlib.contextmanager
def stoppable():
    """A Stop that gets the signals while the block runs."""
    stop, before = Stop(), {s: signal.getsignal(s) for s in Stop.SIGNALS}
    try:
        for s in before:
            signal.signal(s, stop)
        yield stop
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)


# ---------- the listener ----------
class _Turn:
    """One sign-in: what the browser's answer and the waiting command tell each other. `secret` is the part of the return address only this
    sign-in knows, for a service whose no comes back without the state; "" when the state alone tells an answer."""
    def __init__(self, state, secret=""):
        self.path, self.secret = "/callback" + (f"/{secret}" if secret else ""), secret
        self.state, self.query, self.saved, self.why, self.lock = state, None, False, None, threading.Lock()
        self.came, self.ended, self.answered = threading.Event(), threading.Event(), threading.Event()

    def take(self, query):
        """Whether `query` is the answer waited for; only the first one is."""
        state = query.get("state")
        mine = state is not None and secrets.compare_digest(state.encode(), self.state.encode())
        no = bool(self.secret) and state is None and not query.get("code")  # only who knows the address gets here (do_GET), and it can only end the sign-in
        if not (no or mine and (query.get("code") or query.get("error"))):
            return False
        with self.lock:
            if self.query is not None:
                return False
            self.query = query
        self.came.set()
        return True


class _Page(http.server.BaseHTTPRequestHandler):
    timeout = 10  # seconds a connection may say nothing; the wait for `finish` is no read, so it is not cut off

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
        if not secrets.compare_digest(path.encode(), turn.path.encode()):
            return self.send_error(404)
        if not turn.take(dict(urllib.parse.parse_qsl(query, keep_blank_values=True))):
            return self.send_error(400)
        try:
            turn.ended.wait()
            if turn.saved:
                self.page(200, "Compose is signed in. You can close this page.")
            else:
                why = html.escape(turn.why) if turn.why else "The sign-in was not saved. Go back to Compose to see why."
                self.page(500, why + " You can close this page.")
        finally:
            turn.answered.set()


class _Listener(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # a browser that hung up; the default prints a traceback


def _listen(turn):
    """The listener at PORT, else at a free port, already answering."""
    try:
        server = _Listener(("127.0.0.1", PORT), _Page)
    except OSError:
        server = _Listener(("127.0.0.1", 0), _Page)
    server.turn = turn
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
    return server

def sign_in(service, address, finish, seconds=600, stateless_no=False):
    """What `finish(code, verifier, redirect_uri, query)` returns, called here once the person said yes at the page that
    `address(redirect_uri, state, challenge)` names. `finish` exchanges and stores; the browser's page waits for it and says how it
    went. `query` is the whole answer, as a dict. `stateless_no`: the service sends no state back with a no, so the return address holds a
    secret of its own, by which a no is told from a stray request. NotConnected when it was not allowed or not answered in time."""
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    turn = _Turn(state, secrets.token_urlsafe(32) if stateless_no else "")
    server = _listen(turn)
    try:
        redirect_uri = f"http://127.0.0.1:{server.server_address[1]}{turn.path}"
        open_page(address(redirect_uri, state, challenge))
        if not turn.came.wait(seconds):
            raise NotConnected(f"Nobody finished the sign-in to {service} in time, so nothing was changed.")
        if turn.query.get("error") or not turn.query.get("code"):
            word = error_word(turn.query.get("error"))
            raise NotConnected(f"The sign-in to {service} was not allowed{f' ({word})' if word not in ('', 'access_denied') else ''}, so nothing was changed.")
        out = finish(turn.query["code"], verifier, redirect_uri, turn.query)
        turn.saved = True
        return out
    except NotConnected as e:
        turn.why = str(e)  # only these are written for a person; another error could hold a path or a value
        raise
    finally:
        turn.ended.set()
        if turn.query is not None:
            turn.answered.wait(1)  # the process may end right after this: the browser gets its page first
        server.shutdown()
        server.server_close()


# ---------- requests to a service ----------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # what is sent holds a code or a token: it goes nowhere else

def _allowed(url):
    """https to public addresses only: an endpoint read from a service's metadata must not reach into the person's network."""
    if LOCAL and url.startswith(LOCAL + "/"):
        return True
    parts = urllib.parse.urlsplit(url)
    name = (parts.hostname or "").rstrip(".")  # with its last dot an address reads as a name
    if parts.scheme != "https" or not name or "%" in name:  # urllib unquotes the host later, so what is checked here must hold no quoting
        return False
    proxied = "https" in urllib.request.getproxies() and not urllib.request.proxy_bypass(parts.netloc)
    try:
        # shortcut: the connection looks the name up again, so an answer that changes in between is not seen; connect to the address checked here when that matters
        found = socket.getaddrinfo(name, parts.port or 443, type=socket.SOCK_STREAM, flags=socket.AI_NUMERICHOST if proxied else 0)
    except socket.gaierror:  # behind a proxy: a name, not an address, and the proxy's to look up, since this Mac may not be able to
        return proxied and name != "localhost" and not name.endswith(".localhost")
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
    except (ValueError, RecursionError):  # not JSON, or nested without end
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
