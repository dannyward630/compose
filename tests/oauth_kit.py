"""Stand-ins for a browser sign-in, for tests: Kit answers for Linear on 127.0.0.1, and Browser is what fc_signin.open_page is replaced with. `use(test, fc_signin, does)` sets both up for one test."""
import base64, hashlib, http.client, http.server, json, secrets, socket, threading, time, urllib.error, urllib.parse, urllib.request
from unittest import mock


class Kit:
    """What a test may set: `refresh_answer` (status, dict) in place of a renewal's, `slow` (seconds before each tenth of a POST's answer),
    `scope` as granted, `refuse_viewer`, and `metadata`. `live` holds the Authorization values the GraphQL viewer takes; `seen` is
    every request as (name, what was sent), and count(name) how many there were."""
    def __init__(self):
        self.lock, self.seen, self.clients, self.codes, self.refreshes, self.live = threading.Lock(), [], {}, {}, set(), set()
        self.refresh_answer, self.slow, self.scope, self.refuse_viewer = None, 0, "read write", False
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (_Handler,), {"kit": self}))
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.metadata = {"issuer": self.url, "authorization_endpoint": self.url + "/authorize", "token_endpoint": self.url + "/token",
                         "registration_endpoint": self.url + "/register", "revocation_endpoint": self.url + "/revoke",
                         "code_challenge_methods_supported": ["S256"], "scopes_supported": ["read", "write"]}
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.server.shutdown(); self.server.server_close()

    def count(self, name):
        return sum(n == name for n, _ in self.seen)

    def tokens(self):
        access, refresh = secrets.token_hex(16), secrets.token_hex(16)
        self.live.add("Bearer " + access); self.refreshes.add(refresh)
        return 200, {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": 86399, "scope": self.scope}

    def spend(self, sent, verifier):
        """The code's page parameters when the code is good, once, and the verifier matches its challenge."""
        page = self.codes.pop(sent.get("code"), None)
        digest = base64.urlsafe_b64encode(hashlib.sha256((verifier or "").encode()).digest()).rstrip(b"=").decode()
        return page if page and secrets.compare_digest(digest, page["code_challenge"]) else None

    def page(self, q):
        """Where the service's page sends the browser once the person answered (`person`: yes or no), or None for a page asked wrongly."""
        back = q.get("redirect_uri", "")
        if (q.get("code_challenge_method"), q.get("response_type")) != ("S256", "code") or not q.get("code_challenge") or not q.get("state") \
                or back not in self.clients.get(q.get("client_id"), ()):
            return None
        if q.get("person") == "no":
            answer = {"error": "access_denied", "state": q["state"]}
        else:
            code = secrets.token_hex(16)
            self.codes[code] = q
            answer = {"code": code, "state": q["state"], "iss": self.metadata["issuer"]}
        return back + "?" + urllib.parse.urlencode(answer)

    def answer(self, name, sent, auth):
        if name == "register":
            client = secrets.token_hex(8)
            self.clients[client] = sent["redirect_uris"]
            return 201, {**sent, "client_id": client}
        if name == "token":
            page = self.spend(sent, sent.get("code_verifier"))
            ok = page and (page["client_id"], page["redirect_uri"]) == (sent.get("client_id"), sent.get("redirect_uri"))
            return self.tokens() if ok else (400, {"error": "invalid_grant"})
        if name == "refresh":
            if self.refresh_answer:
                return self.refresh_answer
            if sent.get("refresh_token") not in self.refreshes:
                return 400, {"error": "invalid_grant"}
            self.refreshes.discard(sent["refresh_token"])
            return self.tokens()
        if name == "revoke":
            self.live.discard("Bearer " + sent.get("token", "")); self.refreshes.discard(sent.get("token"))
            return 200, {}
        if name == "graphql":
            if self.refuse_viewer or auth not in self.live:
                return 401, {"errors": [{"message": "no", "extensions": {"code": "AUTHENTICATION_ERROR"}}]}
            return 200, {"data": {"viewer": {"id": "u1", "name": "Ann Lee", "organization": {"name": "Acme"}}}}
        return 404, {}


class OpenRouter(Kit):
    """OpenRouter's page and its exchange, at self.url + "/authorize" and "/api/v1/auth/keys". `made` holds every key it made, and `key_answer`
    (status, what is sent as JSON) goes out in place of the key."""
    def __init__(self):
        super().__init__()
        self.made, self.key_answer = [], None

    def page(self, q):
        if q.get("code_challenge_method") != "S256" or not q.get("code_challenge") or not q.get("state"):
            return None
        if q.get("person") == "no":
            return q["callback_url"]  # neither a code nor the state
        code = secrets.token_hex(16)
        self.codes[code] = q
        return q["callback_url"] + "?" + urllib.parse.urlencode({"code": code, "state": q["state"]})

    def answer(self, name, sent, auth):
        if name != "api/v1/auth/keys" or sent.get("code_challenge_method") != "S256" or not self.spend(sent, sent.get("code_verifier")):
            return 403, {"error": {"code": 403, "message": "Invalid code or code_verifier"}}
        self.made.append("sk-or-v1-" + secrets.token_hex(32))
        return self.key_answer or (200, {"key": self.made[-1], "user_id": "user_1"})


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, out, headers=(), pause=0):
        body = json.dumps(out).encode()
        try:
            self.send_response(status)
            for h in (("Content-Type", "application/json"), ("Content-Length", str(len(body))), *headers):
                self.send_header(*h)
            self.end_headers()
            step = len(body) // 10 + 1 if pause else len(body)
            for i in range(0, len(body), step):
                time.sleep(pause)
                self.wfile.write(body[i:i + step]); self.wfile.flush()
        except OSError:
            pass  # the caller stopped waiting

    def do_GET(self):
        path, _, query = self.path.partition("?")
        q, kit = dict(urllib.parse.parse_qsl(query)), self.kit
        name = "authorize" if path == "/authorize" else "metadata"
        with kit.lock:
            kit.seen.append((name, q))
            to = kit.page(q) if name != "metadata" else None
        if to:
            return self.reply(302, {}, [("Location", to)])
        out = {"/.well-known/oauth-protected-resource/mcp": {"resource": kit.url + "/mcp", "authorization_servers": [kit.url]},
               "/.well-known/oauth-authorization-server": kit.metadata}.get(path)
        self.reply(200 if out else 400 if name != "metadata" else 404, out or {})

    def do_POST(self):
        raw, kit = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode(), self.kit
        sent = json.loads(raw) if self.headers.get_content_type() == "application/json" else dict(urllib.parse.parse_qsl(raw))
        name = self.path.strip("/")
        name = "refresh" if name == "token" and sent.get("grant_type") == "refresh_token" else name
        with kit.lock:
            kit.seen.append((name, sent))
            answer = kit.answer(name, sent, self.headers.get("Authorization"))
        self.reply(*answer, pause=kit.slow)


class Browser:
    """fc_signin.open_page's stand-in. `does`: "yes", "no" (the person refuses), "strays" (what must be turned away, then yes) or "away"
    (the page is opened and never answered). `pages` is [(status, headers, text)] of what this Mac's listener showed, after done()."""
    def __init__(self, does="yes"):
        self.does, self.pages, self.back, self.thread = does, [], None, None

    def __call__(self, url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.back = urllib.parse.urlsplit(q.get("redirect_uri") or q["callback_url"])
        self.thread = threading.Thread(target=self.visit, args=(url, q["state"]), daemon=True)
        self.thread.start()

    def visit(self, url, state):
        if self.does == "away":
            return
        with socket.create_connection((self.back.hostname, self.back.port)):  # browsers open idle connections first
            if self.does == "strays":
                good = f"code=x&state={state}"
                for method, target, host in (("GET", "/callback?code=x&state=wrong", None), ("GET", "/callback?code=x", None), ("GET", "/callback?error=no", None),
                                             ("GET", "/callback?" + good, "evil.example"), ("GET", "/other?" + good, None), ("POST", "/callback?" + good, None)):
                    self.ask(method, target, host)
            opener = urllib.request.build_opener(_Stop)
            try:
                opener.open(url + ("&person=no" if self.does == "no" else ""), timeout=10).close()
            except urllib.error.HTTPError as e:
                to = e.headers.get("Location"); e.close()
                if to:
                    self.ask("GET", to[to.index("/callback"):])

    def ask(self, method, target, host=None):
        c = http.client.HTTPConnection(self.back.hostname, self.back.port, timeout=10)
        c.request(method, target, headers={"Host": host} if host else {})
        r = c.getresponse()
        self.pages.append((r.status, dict(r.getheaders()), r.read().decode()))
        c.close()

    def done(self):
        self.thread.join(10)
        return self.pages


class _Stop(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def use(test, fc_signin, does="yes", service=Kit):
    """(kit, browser) in place for `test`, and any free port instead of the real one."""
    kit, browser = service(), Browser(does)
    test.addCleanup(kit.close)
    for name, value in (("LOCAL", kit.url), ("PORT", 0), ("open_page", browser)):
        p = mock.patch.object(fc_signin, name, value); p.start(); test.addCleanup(p.stop)
    return kit, browser
