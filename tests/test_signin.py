import hermetic  # first: no test sees the real home
import http.server, io, os, signal, socket, subprocess, sys, tempfile, threading, time, unittest
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_auth, fc_config, fc_core, fc_hooks, fc_key, fc_keys, fc_linear, fc_linearagent, fc_linearapi, fc_linearstore, fc_lineartools, fc_reroute, fc_signin, fc_signlinear, fc_signopenrouter
import linear_agent_kit, oauth_kit


class SignIn(unittest.TestCase):
    def sign_in(self, does="yes", finish=lambda *a: a, **kw):
        self.kit, self.browser = oauth_kit.use(self, fc_signin, does)
        def address(back, state, challenge):
            _, client = fc_signin.request(self.kit.metadata["registration_endpoint"], body={"redirect_uris": [back]})
            self.client = client["client_id"]
            return self.kit.metadata["authorization_endpoint"] + "?" + urllib.parse.urlencode(
                {"state": state, "code_challenge": challenge, "code_challenge_method": "S256", "redirect_uri": back, "client_id": self.client, "response_type": "code"})
        return fc_signin.sign_in("Linear", address, finish, **kw)

    def closed(self):
        with self.assertRaises(OSError):
            socket.create_connection((self.browser.back.hostname, self.browser.back.port), 5).close()

    def test_a_yes_is_exchanged_before_the_page_says_so(self):
        def finish(code, verifier, back, query):
            self.assertEqual((self.browser.pages, query["iss"]), ([], self.kit.url))
            form = {"grant_type": "authorization_code", "code": code, "code_verifier": verifier, "redirect_uri": back, "client_id": self.client}
            self.secrets = (code, verifier, query["state"])
            return [fc_signin.request(self.kit.url + "/token", form=form)[0] for _ in range(2)]
        self.assertEqual(self.sign_in(finish=finish), [200, 400])  # the stand-in checks the challenge, and takes a code once
        [(status, headers, text)] = self.browser.done()
        self.assertEqual((status, headers["Cache-Control"], headers["Referrer-Policy"]), (200, "no-store", "no-referrer"))
        self.assertFalse([s for s in self.secrets if s in text])
        self.closed()

    def test_strays_are_turned_away_and_the_real_answer_still_counts(self):
        self.assertNotEqual(self.sign_in("strays")[0], "x")
        self.assertEqual([p[0] for p in self.browser.done()], [400, 400, 400, 403, 404, 405, 200])

    def test_a_no_ends_it(self):
        with self.assertRaisesRegex(fc_signin.NotConnected, "was not allowed, so"):
            self.sign_in("no")
        [(status, _, text)] = self.browser.done()
        self.assertEqual(status, 500)
        self.assertIn("The sign-in to Linear was not allowed, so nothing was changed. You can close this page.", text)

    def test_the_page_says_why_only_in_compose_s_own_words(self):
        for error, said in ((fc_signin.NotConnected("No <b> & such."), "No &lt;b&gt; &amp; such. You can close this page."),
                            (OSError("/secret/path"), "Go back to Compose to see why.")):
            with self.subTest(said), self.assertRaises(type(error)):
                self.sign_in(finish=mock.Mock(side_effect=error))
            [(status, headers, text)] = self.browser.done()
            self.assertEqual((status, headers["Cache-Control"], headers["Referrer-Policy"]), (500, "no-store", "no-referrer"))
            self.assertIn(said, text)
            self.assertNotIn("/secret", text)

    def test_an_idle_connection_ends_while_the_answer_waits(self):
        def finish(*a):
            with socket.create_connection((self.browser.back.hostname, self.browser.back.port), 5) as idle:
                return idle.recv(1)
        with mock.patch.object(fc_signin._Page, "timeout", 0.1):
            self.assertEqual(self.sign_in(finish=finish), b"")
        self.assertEqual([p[0] for p in self.browser.done()], [200])

    def test_no_answer_and_a_ctrl_c_close_the_listener(self):
        with self.assertRaisesRegex(fc_signin.NotConnected, "in time"):
            self.sign_in("away", seconds=0.1)
        self.closed()
        with self.assertRaises(KeyboardInterrupt):
            self.sign_in(finish=mock.Mock(side_effect=KeyboardInterrupt))
        self.assertEqual([p[0] for p in self.browser.done()], [500])  # nothing was saved, and the page says that
        self.closed()

    def test_a_second_signal_does_not_cut_the_way_out_short(self):
        me, shutdown, ends = threading.main_thread().ident, fc_signin._Listener.shutdown, []
        def closing(server):
            signal.pthread_kill(me, signal.SIGINT)
            shutdown(server)
            ends.append("closed")
        with mock.patch.object(fc_signin._Listener, "shutdown", closing), self.assertRaises(SystemExit) as e, fc_signin.stoppable():
            threading.Timer(0.2, signal.pthread_kill, (me, signal.SIGTERM)).start()
            self.sign_in("away", seconds=10)
        self.assertEqual((e.exception.code, ends), (128 + signal.SIGTERM, ["closed"]))
        self.closed()

    def test_a_taken_port_gives_another(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0)); s.listen()
            with mock.patch.object(fc_signin, "PORT", s.getsockname()[1]):
                server = fc_signin._listen(fc_signin._Turn("s"))
            self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
            self.assertNotEqual(server.server_address[1], s.getsockname()[1])

    def test_what_may_be_shown_of_a_reply(self):
        self.assertEqual([fc_signin.plain(t) for t in ("Ann\x1b[31m\nLee\u202e", "\u5c71\u7530\u3000\u592a", "x" * 99, None)], ["Ann[31m Lee", "\u5c71\u7530 \u592a", "x" * 80, ""])
        self.assertEqual([fc_signin.error_word(w) for w in ("invalid_grant", "sk-or-1", "a" * 41, "ok\n", {})], ["invalid_grant", "", "", "", ""])


PROXY = {"https": "http://proxy.test"}


class RemoveKey(unittest.TestCase):
    def test_only_a_key_of_its_own_is_removed_and_the_line_names_what_is_used_then(self):
        path = Path(tempfile.mkdtemp()) / "auth.json"
        for spaces, name, said, left in (
                ({"default": {"openrouter": "sk-d"}, "acme": {"openrouter": "sk-a", "linear": "l"}}, "acme", "Removed .*default workspace's", {"default": {"openrouter": "sk-d"}, "acme": {"linear": "l"}}),
                ({"default": {"openrouter": "sk-d"}}, "default", "Removed the OpenRouter key of workspace default.$", {"default": {}}),
                ({"default": {"openrouter": "sk-d"}}, "acme", "uses the default workspace's, so nothing", None),
                ({"default": {"openrouter": "sk-d"}, "acme": {"openrouter": ""}}, "acme", "has no OpenRouter key, so nothing", None)):
            with self.subTest(name=name, said=said), redirect_stdout(io.StringIO()) as out:
                fc_auth.write_auth(path, {"workspaces": spaces})
                try:
                    fc_signin.remove_key(path, name, "openrouter", "OpenRouter")
                except fc_signin.NotConnected as e:
                    print(e)
                self.assertRegex(out.getvalue().strip(), said)
                self.assertEqual(fc_auth.read_auth(path)["workspaces"], left or spaces)

    def test_the_copy_of_a_removed_key_goes_too_and_another_keys_copy_stays(self):
        path = Path(tempfile.mkdtemp()) / "auth.json"
        copy = path.with_name("openrouter.key")
        for held in ("sk-a", "sk-other"):
            fc_auth.write_auth(path, {"workspaces": {"acme": {"openrouter": "sk-a"}}})
            copy.write_text(held)
            with redirect_stdout(io.StringIO()):
                fc_signin.remove_key(path, "acme", "openrouter", "OpenRouter")
            self.assertEqual(copy.exists(), held == "sk-other")
        fc_auth.write_auth(path, {"workspaces": {"acme": {"openrouter": "sk-a"}}})
        copy.chmod(0)
        with self.assertRaisesRegex(fc_signin.NotConnected, "openrouter.key, .* no saved key was changed"):
            fc_signin.remove_key(path, "acme", "openrouter", "OpenRouter")
        self.assertEqual(fc_auth.read_auth(path)["workspaces"]["acme"], {"openrouter": "sk-a"})

    def test_a_workspaces_copies_go_together_or_not_at_all_and_only_from_the_folder(self):
        d = Path(tempfile.mkdtemp()) / "in"
        d.mkdir()
        files = {n: d / f"{n}.key" for n in ("openrouter", "work.openrouter", "lm-studio", "work.lm-studio", "ollama", "work.ollama", "../out")}  # work.: of a turn under a picked workspace
        def put():
            for f in files.values():
                f.write_text("sk-a")
        own = {"openrouter": "sk-a", "linear": "sk-a", "provider:lm-studio": "sk-a", "provider:ollama": "sk-b", "provider:../out": "sk-a", "provider:gone": "sk-a"}
        put()
        fc_signin.drop_copies(d / "auth.json", own)
        self.assertEqual([n for n, f in files.items() if f.exists()], ["ollama", "work.ollama", "../out"])
        put()
        files["lm-studio"].chmod(0)
        with self.assertRaisesRegex(fc_signin.NotConnected, "lm-studio.key, "):
            fc_signin.drop_copies(d / "auth.json", own)
        self.assertTrue(all(f.exists() for f in files.values()))


class Request(unittest.TestCase):
    def test_only_https_to_public_addresses_is_asked(self):
        for url, addresses, proxy, asked in (("https://a.test/x", ["8.8.8.8", "2606:4700::1"], {}, True), ("https://a.test/x", ["8.8.8.8", "10.0.0.1"], {}, False),
                                             ("https://a.test/x", ["::1"], {}, False), ("http://a.test/x", ["8.8.8.8"], {}, False),
                                             ("https://a.test/x", None, PROXY, True), ("https://localhost./x", None, PROXY, False), ("https://127.1/x", ["127.0.0.1"], PROXY, False),
                                             ("https://%31%32%37.0.0.1/x", None, PROXY, False), ("https://%6cocalhost/x", None, PROXY, False), ("https://10.0.0.1./x", ["10.0.0.1"], PROXY, False)):
            with self.subTest(url=url, addresses=addresses, proxy=proxy), mock.patch.object(fc_signin.urllib.request, "build_opener") as opener, \
                    mock.patch.object(fc_signin.urllib.request, "getproxies", return_value=proxy), mock.patch.object(fc_signin.urllib.request, "proxy_bypass", return_value=False), \
                    mock.patch.object(fc_signin.socket, "getaddrinfo", side_effect=None if addresses else socket.gaierror, return_value=[(0, 0, 0, "", (a, 443)) for a in addresses or ()]):
                opener.return_value.open.side_effect = OSError
                self.assertEqual(fc_signin.request(url), (None, {}))
                self.assertEqual(opener.called, asked)

    def test_a_redirect_a_long_a_slow_and_no_answer(self):
        kit, _ = oauth_kit.use(self, fc_signin)
        meta = kit.url + "/.well-known/oauth-authorization-server"
        self.assertEqual(fc_signin.request(meta), (200, kit.metadata))
        kit.clients["c"] = [kit.url + "/callback"]
        page = {"redirect_uri": kit.url + "/callback", "client_id": "c", "response_type": "code", "state": "s", "code_challenge": "c", "code_challenge_method": "S256"}
        self.assertEqual(fc_signin.request(f"{kit.url}/authorize?{urllib.parse.urlencode(page)}"), (302, {}))
        with mock.patch.object(kit, "metadata", {"a": "x" * 9}), mock.patch.object(fc_signin.json, "loads", side_effect=RecursionError):
            self.assertEqual(fc_signin.request(meta), (200, {}))
        with mock.patch.object(fc_signin, "BODY_LIMIT", 50):
            self.assertEqual(fc_signin.request(meta), (None, {}))
        kit.slow = 0.1  # each byte in time, the whole not
        self.assertEqual(fc_signin.request(kit.url + "/graphql", body={}, seconds=0.4), (None, {}))
        kit.close()
        self.assertEqual(fc_signin.request(meta), (None, {}))


class OpenRouter(unittest.TestCase):
    """fc_signopenrouter against the stand-in, through the command."""
    def setUp(self):
        self.kit, self.browser = oauth_kit.use(self, fc_signin, service=oauth_kit.OpenRouter)
        self.path = Path(tempfile.mkdtemp()) / "auth.json"
        for name, at in (("PAGE", "/authorize"), ("EXCHANGE", "/api/v1/auth/keys")):
            p = mock.patch.object(fc_signopenrouter, name, self.kit.url + at); p.start(); self.addCleanup(p.stop)

    def run_it(self, action="connect", ws="acme"):
        """(exit code, what was printed) of the command; never a key."""
        code = 0
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(out):
            try:
                fc_signlinear.command(action, self.path, ws, False)
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else print(e.code) or 1
        for key in self.kit.made:
            self.assertNotIn(key, out.getvalue())
        return code, out.getvalue().strip()

    def held(self, ws="acme"):
        """(the key `ws` uses, the workspace whose sign-in gave it)."""
        auth = fc_auth.read_auth(self.path)
        return fc_auth.workspace_key(auth, ws, "openrouter"), fc_auth.browser_key(auth, ws, "openrouter")

    def test_the_key_is_stored_as_a_pasted_one_and_known_as_signed_in_until_another_is_there(self):
        fc_auth.write_auth(self.path, {"workspaces": {"acme": {"openrouter": "sk-old", "linear": "lin"}}})
        self.assertEqual(self.run_it(), (0, "Connected workspace acme to OpenRouter."))
        self.assertEqual(fc_auth.read_auth(self.path)["workspaces"], {"acme": {"openrouter": self.kit.made[0], "linear": "lin"}})
        self.assertEqual((self.held(), self.held("other")[1]), ((self.kit.made[0], "acme"), None))
        [asked] = [q for name, q in self.kit.seen if name == "authorize"]
        self.assertEqual((asked["key_label"], set(asked)), ("Compose (acme)", {"callback_url", "code_challenge", "code_challenge_method", "state", "key_label"}))
        self.assertIn(self.kit.made[0], fc_core.SECRET_VALUES)
        self.assertIn('The key the sign-in before made, named "Compose (acme)" unless you changed that, still exists at OpenRouter: delete the older one at openrouter.ai/settings/keys.', self.run_it()[1])
        self.assertEqual(self.held(), (self.kit.made[1], "acme"))
        with fc_auth.change(self.path) as auth:  # as a compose does that knows no sign-ins
            auth["workspaces"]["acme"]["openrouter"] = "sk-pasted"
        self.assertEqual(self.held(), ("sk-pasted", None))
        self.assertNotIn("sign-in before", self.run_it("connect")[1])
        fc_auth.set_key(self.path, "acme", "openrouter", self.kit.made[2])
        self.assertEqual(self.held(), (self.kit.made[2], None))

    def test_a_sign_in_of_the_default_workspace_is_inherited_and_ended_only_there(self):
        self.run_it(ws="default")
        self.assertEqual(self.held(), (self.kit.made[0], "default"))
        self.assertIn("uses the default workspace's, so nothing", self.run_it("disconnect")[1])
        self.path.with_name("openrouter.key").write_text(self.kit.made[0])
        self.assertEqual(self.run_it("disconnect", "default"), (0, "Removed the OpenRouter key of workspace default.\n"
                         'The key the sign-in made, named "Compose (default)" unless you changed that, still exists at OpenRouter: delete it at openrouter.ai/settings/keys.'))
        self.assertEqual((self.held("default"), self.path.with_name("openrouter.key").exists()), ((None, None), False))
        fc_auth.set_key(self.path, "acme", "openrouter", "sk-pasted")
        self.assertEqual(self.run_it("disconnect"), (0, "Removed the OpenRouter key of workspace acme."))

    def test_a_no_ends_it_and_who_guesses_the_port_neither_ends_nor_wins_it(self):
        self.browser.does = "no"
        self.assertEqual(self.run_it(), (1, "The sign-in to OpenRouter was not allowed, so nothing was changed."))
        self.assertEqual([p[0] for p in self.browser.done()], [500])
        def visit(url, state):
            secret = self.browser.back.path
            for target in ("/callback", f"/callback?code=x&state={state}", secret + "x", secret + "?code=x", secret + "?code=x&state=wrong", secret + "?error=no&state=wrong"):
                self.browser.ask("GET", target)
            oauth_kit.Browser.visit(self.browser, url, state)
        self.browser.does, self.browser.pages = "yes", []
        with mock.patch.object(self.browser, "visit", visit):
            self.assertEqual(self.run_it()[0], 0)
        self.assertEqual([p[0] for p in self.browser.done()], [404, 404, 404, 400, 400, 400, 200])

    def test_an_answer_without_a_usable_key_changes_nothing_and_says_when_one_may_be_there(self):
        fc_auth.write_auth(self.path, {"workspaces": {"acme": {"openrouter": "sk-old"}}})
        for answer, said, unsure in (((403, {"error": {"code": 403}}), "took too long", False), ((200, {"user_id": "u"}), "cannot use, so", True), ((200, "no object"), "cannot use, so", True),
                                     ((200, {"key": "sk-or-v1-a\nb: c"}), "cannot use, so", True), ((400, {"error": "sk-or-x"}), r"\(error 400\)", False), ((502, {}), "did not answer", True)):
            with self.subTest(answer=answer):
                self.kit.key_answer = answer
                code, text = self.run_it()
                self.assertRegex(text, said + (".*If the sign-in made a key, .*delete it at openrouter.ai/settings/keys" if unsure else ".*[^s]$"))
                self.assertEqual((code, "If the sign-in made" in text, self.held()), (1, unsure, ("sk-old", None)))
                self.assertNotIn("sk-or", text)

    def test_an_interruption_or_a_full_disk_stores_nothing_half_made_and_names_the_key_left_there(self):
        me, answer, change, write = threading.main_thread().ident, self.kit.answer, fc_auth.change, fc_auth.write_auth
        for sig, ends in ((signal.SIGINT, 130), (signal.SIGTERM, 143), (signal.SIGHUP, 129)):
            def then(do, first=True, skip=0):  # `do`, and the signal to this process before or after it, from the call after `skip`
                calls = []
                def run(*a):
                    calls.append(a)
                    if first and len(calls) > skip: signal.pthread_kill(me, sig)
                    out = do(*a)
                    if not first: signal.pthread_kill(me, sig)
                    return out
                return run
            for when, patch, left, stored in (
                    ("the page is open", mock.patch.object(self.browser, "visit", then(lambda *a: None)), False, False),
                    ("the code is exchanged", mock.patch.object(self.kit, "answer", then(answer)), True, False),
                    ("right before it is stored", mock.patch.object(fc_auth, "change", then(change, skip=1)), True, False),
                    ("it is being stored", mock.patch.object(fc_auth, "write_auth", then(write)), False, True),
                    ("right after it", mock.patch.object(fc_auth, "write_auth", then(write, False)), False, True)):
                with self.subTest(when=when, sig=sig):
                    write(self.path, {"workspaces": {"acme": {"openrouter": "sk-old"}}})
                    mine = mock.Mock()
                    before = signal.signal(sig, mine)
                    try:
                        with patch:
                            code, text = self.run_it()
                        self.assertIs(signal.getsignal(sig), mine)
                    finally:
                        signal.signal(sig, before)
                    mine.assert_not_called()
                    self.assertEqual((code, 'The key the sign-in made, named "Compose (acme)"' in text, self.held()), (0, False, (self.kit.made[-1], "acme")) if stored else (ends, left, ("sk-old", None)))
        with mock.patch.object(fc_auth, "write_auth", side_effect=OSError("disk full")):
            self.assertRegex(self.run_it()[1], 'could not save the key .*so nothing was changed. The key the sign-in made, named "Compose .acme."')

    def test_the_script_for_the_real_try_shows_no_key_and_leaves_no_home(self):
        """scripts/openrouter_once.py in a process of its own, against the stand-in; only its call of `doctor` is stood in for."""
        root, temp = Path(__file__).resolve().parents[1], tempfile.mkdtemp()
        code = ("import sys; sys.path[:0] = sys.argv[1:4]; import oauth_kit, fc_auth, fc_signin, fc_signopenrouter as o, openrouter_once as once; url = sys.argv[4]\n"
                "fc_signin.LOCAL, fc_signin.PORT, fc_signin.open_page, o.PAGE, o.EXCHANGE = url, 0, oauth_kit.Browser(), url + '/authorize', url + '/api/v1/auth/keys'\n"
                "once.KEY_INFO = url + '/.well-known/oauth-authorization-server'\n"
                "def doctor():\n"
                "    import fc_config, fc_ready; return {'keys': {'openrouter': 'ok'}, 'accounts': {'openrouter': {**fc_ready.account('openrouter', 'ok', {}), 'can_sign_in': True}}}\n"
                "once.doctor = doctor; once.main()")
        self.kit.metadata = {"data": {"label": "sk-or-v1-abc...def", "usage": 25.5}}
        for answer, passed, failed in ((None, 6, 0), ((502, {}), 1, 1)):
            self.kit.key_answer = answer
            r = subprocess.run([sys.executable, "-c", code, *(str(root / d) for d in ("bin", "tests", "scripts")), self.kit.url], capture_output=True, text=True, timeout=60, env={**os.environ, "TMPDIR": temp})
            self.assertEqual((r.stdout.count("passed: "), r.stdout.count("FAILED: "), r.returncode, r.stderr), (passed, failed, failed, ""), r.stdout)
            self.assertFalse([w for w in (*self.kit.made, "sk-or", "25.5") if w in r.stdout])
            self.assertEqual(('If the sign-in made a key, named "Compose (default)" unless you changed that, delete it' in r.stdout, os.listdir(temp)), (bool(failed), []))


class Linear(unittest.TestCase):
    """fc_signlinear against the stand-in, and fc_linearapi's questions with what it holds."""
    ME = {"user": {"id": "u1", "name": "Ann Lee", "organization": {"name": "Acme", "url": "https://linear.app/acme"}}}

    def setUp(self):
        with mock.patch.object(oauth_kit, "Kit", linear_agent_kit.Agent):
            self.kit, self.browser = oauth_kit.use(self, fc_signin)
        self.kit.answers, self.teams = {"GetCurrentUser": self.ME}, ["Engineering"]
        self.path = Path(tempfile.mkdtemp()) / "auth.json"
        for p in (mock.patch.object(fc_signlinear, "MCP", self.kit.url + "/mcp"), mock.patch.dict(os.environ, {"LINEAR_URL": self.kit.url + "/graphql"}),
                  mock.patch.object(fc_config, "AUTH_PATH", self.path), mock.patch.object(fc_config, "WORKSPACE", "acme"), mock.patch.object(fc_config, "LINEAR_KEY", None),
                  mock.patch.object(fc_signlinear, "TOKENS", {}), mock.patch.dict(fc_linearagent.ROOTS, {
                      ("query", "teams"): lambda door, field: [{"name": n} for n in self.teams], ("query", "issue"): lambda door, field: door.read("GetCurrentUser", {})})):
            p.start(); self.addCleanup(p.stop)
        fc_lineartools.keep(self.path, "acme", at=time.time())  # today's look at the tools is made: test_linear_expected.py has the looks

    def record(self, ws="acme"):
        return fc_auth.read_auth(self.path).get("oauth", {}).get(ws, {}).get("linear")

    def run_it(self, do, ws="acme"):
        """What `do` printed or was refused with; never a token."""
        with redirect_stdout(io.StringIO()) as out:
            try:
                do(self.path, ws)
            except fc_signin.NotConnected as e:
                print(e)
        for secret in [a.split()[-1] for a in self.kit.live] + list(self.kit.refreshes):
            self.assertNotIn(secret, out.getvalue())
        return out.getvalue().strip()

    def signed_in(self, left=3600, **more):
        """A sign-in the stand-in knows, with `left` seconds to go, as stored for acme; default has a key."""
        got = self.kit.tokens()[1]
        record = {"client_id": "c", "redirect_uri": "r", "token_endpoint": self.kit.url + "/token", "revocation_endpoint": self.kit.url + "/revoke",
                  "access": got["access_token"], "refresh": got["refresh_token"], "expires_at": time.time() + left, **more}
        fc_auth.write_auth(self.path, {"workspaces": {"default": {"linear": "lin_default"}}, "oauth": {"acme": {"linear": record}}})
        fc_config.LINEAR_KEY = fc_signlinear.token(fc_auth.read_auth(self.path), "acme")
        return record

    def viewer(self):
        return fc_linearapi.linear_gql("{ viewer { name } }", {})["viewer"]["name"]

    def test_connect_replaces_a_key_and_a_second_one_uses_the_registration_again(self):
        fc_auth.write_auth(self.path, {"workspaces": {"acme": {"linear": "lin_old", "openrouter": "sk"}}})
        held = []
        self.kit.answers["GetCurrentUser"] = lambda a: (held.append(self.record()), self.ME)[1]
        self.assertEqual(self.run_it(fc_signlinear.connect), "Connected Linear workspace Acme as Ann Lee\nTeams it can see: Engineering")
        self.assertEqual((held, fc_signlinear.UNSAVED, self.kit.count("graphql")), ([None], {}, 0))  # who it is was asked before anything was stored
        first = self.record()
        self.assertEqual(fc_auth.read_auth(self.path)["workspaces"], {"acme": {"openrouter": "sk"}})
        self.assertIn("Bearer " + first["access"], self.kit.live)
        with mock.patch.object(fc_signin, "PORT", urllib.parse.urlsplit(first["redirect_uri"]).port):
            self.run_it(fc_signlinear.connect)
        self.assertNotEqual(self.record()["access"], first["access"])
        self.assertEqual((self.record()["client_id"], self.kit.count("register"), self.kit.count("revoke")), (first["client_id"], 1, 0))
        self.run_it(fc_signlinear.connect, "other")  # Linear ties the choice of its workspace to a registration
        self.assertEqual(self.kit.count("register"), 2)

    def test_connect_names_five_teams_at_most_and_a_sign_in_whose_teams_cannot_be_asked_is_kept(self):
        for teams, said in ((list("ABCDE"), "Teams it can see: A, B, C, D, E"), (list("ABCDEFGH"), "Teams it can see: A, B, C, D, E and 3 more"), ([], "Teams it can see: none"),
                            (None, "Compose could not ask Linear which teams it can see.")):
            with self.subTest(said):
                self.teams = teams
                self.assertEqual(self.run_it(fc_signlinear.connect).splitlines(), ["Connected Linear workspace Acme as Ann Lee", said])
                self.assertIn("Bearer " + self.record()["access"], self.kit.live)

    def test_what_is_refused_is_revoked_and_the_key_stays(self):
        blocked = (403, {"cf-mitigated": "challenge"})
        for setting, value, said in (("always", 401, "^Linear signed you in and then did not accept that sign-in, so nothing was changed. Try again, or use a key.$"), ("scope", "read", "read only"),
                                     ("always", blocked, "try another network, or later. Nothing was changed.$"), ("answers", {"GetCurrentUser": {"user": {"name": "Ann"}}}, "Nothing was changed.$")):
            with self.subTest(setting), mock.patch.object(self.kit, setting, value):
                fc_auth.write_auth(self.path, {"workspaces": {"acme": {"linear": "lin_old"}}})
                revoked = self.kit.count("revoke")
                self.assertRegex(self.run_it(fc_signlinear.connect), said)
                self.assertEqual(fc_auth.read_auth(self.path), {"workspaces": {"acme": {"linear": "lin_old"}}})
                self.assertEqual((self.kit.count("revoke") - revoked, self.kit.live), (2, set()))

    def test_an_interruption_revokes_a_sign_in_that_is_not_stored_and_never_one_that_is(self):
        me, tokens, change, write = threading.main_thread().ident, self.kit.tokens, fc_auth.change, fc_auth.write_auth
        for sig, ends in ((signal.SIGINT, KeyboardInterrupt), (signal.SIGTERM, SystemExit), (signal.SIGHUP, SystemExit)):
            def then(do, first=True):  # `do`, and the signal to this process before or after it
                def run(*a):
                    if first: signal.pthread_kill(me, sig)
                    out = do(*a)
                    if not first: signal.pthread_kill(me, sig)
                    return out
                return run
            for when, patch, stored in (
                    ("the code is exchanged", mock.patch.object(self.kit, "tokens", then(tokens)), False),
                    ("Linear is asked who it is", mock.patch.object(self.kit, "answers", {"GetCurrentUser": then(lambda a: time.sleep(0.5) or self.ME)}), False),
                    ("right before it is stored", mock.patch.object(fc_auth, "change", then(change)), False),
                    ("it is being stored", mock.patch.object(fc_auth, "write_auth", then(write)), True), ("right after it", mock.patch.object(fc_auth, "write_auth", then(write, False)), True)):
                with self.subTest(when=when, sig=sig):
                    fc_auth.write_auth(self.path, {"workspaces": {"acme": {"linear": "lin_old"}}, "oauth": {"acme": {"linear": {"access": "x"}}} if when == "right before it is stored" else {}})
                    held, revoked = fc_auth.read_auth(self.path), self.kit.count("revoke")
                    mine = mock.Mock()
                    before = signal.signal(sig, mine)
                    try:
                        with patch:
                            if stored:
                                self.assertIn("Connected Linear workspace Acme", self.run_it(fc_signlinear.connect))
                            else:
                                with self.assertRaises(ends) as e:
                                    self.run_it(fc_signlinear.connect)
                                self.assertEqual(getattr(e.exception, "code", 128 + sig), 128 + sig)
                        self.assertIs(signal.getsignal(sig), mine)
                    finally:
                        signal.signal(sig, before)
                    mine.assert_not_called()
                    self.assertEqual(self.browser.done()[-1][0], 200 if stored else 500)
                    if stored:
                        self.assertIn("Bearer " + self.record()["access"], self.kit.live)
                        self.assertEqual(self.kit.count("revoke"), revoked)
                        self.kit.live.clear(); self.kit.refreshes.clear()
                    else:
                        self.assertEqual((fc_auth.read_auth(self.path), self.kit.count("revoke") - revoked, self.kit.live, self.kit.refreshes), (held, 2, set(), set()))
                        self.assertEqual(fc_signlinear.UNSAVED, {})

    def test_an_interruption_does_not_cut_the_revocation_of_a_refused_sign_in_short(self):
        ask = fc_signin.request
        def request(url, **kw):
            if url.endswith("/revoke"):
                signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
            return ask(url, **kw)
        with mock.patch.object(self.kit, "scope", "read"), mock.patch.object(fc_signin, "request", request):
            self.assertIn("read only", self.run_it(fc_signlinear.connect))
        self.assertEqual((self.kit.count("revoke"), self.kit.live), (2, set()))

    def test_an_interruption_does_not_wait_long_for_a_revocation_nobody_answers(self):
        asked, ask = [], fc_signin.request
        def request(url, seconds=20, **kw):
            if url.endswith("/revoke"):
                return asked.append(seconds) or (None, {})
            return ask(url, seconds=seconds, **kw)
        with mock.patch.object(fc_signin, "request", request), mock.patch.object(fc_signlinear, "door", side_effect=KeyboardInterrupt) as door, self.assertRaises(KeyboardInterrupt):
            self.run_it(fc_signlinear.connect)
        self.assertEqual((asked, door.call_args.args[-1]), ([2, 2], 20))

    def test_metadata_or_an_answer_of_another_server_is_refused(self):
        for change in ({"issuer": "https://evil.test"}, {"code_challenge_methods_supported": ["plain"]}, {"token_endpoint": "http://evil.test/token"}):
            with self.subTest(change), mock.patch.object(self.kit, "metadata", {**self.kit.metadata, **change}):
                self.assertIn("cannot use", self.run_it(fc_signlinear.connect))
        with mock.patch.object(fc_signin, "sign_in", side_effect=lambda s, address, finish: finish("c", "v", "r", {"iss": "https://evil.test"})):
            self.assertIn("did not come from Linear", self.run_it(fc_signlinear.connect))
        self.assertEqual((self.kit.count("authorize"), self.kit.count("token")), (0, 0))

    def test_what_each_answer_to_a_renewal_does(self):
        gone, lost = {"access", "refresh", "expires_at"}, fc_signlinear.SignInNeeded
        for answer, left, dropped, raises in (
                (None, 30, set(), None), ((200, {"access_token": "new", "expires_in": 99}), 30, set(), None),
                ((400, {"error": "invalid_grant"}), 30, gone, lost), ((401, {"error": "invalid_client"}), 30, gone | {"client_id", "redirect_uri"}, lost),
                ((400, {"error": "unauthorized_client"}), 30, gone | {"client_id", "redirect_uri"}, lost),
                ((500, {"error": "invalid_grant"}), 30, None, None), ((429, {}), -1, None, ConnectionError), ((200, {"access_token": "a\nb"}), -1, None, ConnectionError)):
            with self.subTest(answer=answer, left=left):
                old, self.kit.refresh_answer = self.signed_in(left), answer
                if raises:
                    with self.assertRaises(raises):
                        fc_signlinear.header(self.path, "acme")
                else:
                    self.assertEqual(fc_signlinear.header(self.path, "acme"), "Bearer " + self.record()["access"])
                now = self.record()
                if dropped is None:
                    self.assertEqual(now, old)
                    continue
                self.assertEqual((set(old) - set(now), "lost_at" in now), (dropped, bool(dropped)))
                if not dropped:
                    self.assertNotEqual(now["access"], old["access"])
                    self.assertEqual(now["refresh"] == old["refresh"], answer is not None)  # none came: the old one stays
                    self.assertLessEqual({now["access"], now["refresh"]}, fc_core.SECRET_VALUES)

    def test_two_at_once_make_one_renewal(self):
        self.signed_in(-1)
        self.kit.slow, got = 0.02, []
        both = [threading.Thread(target=lambda: got.append(fc_signlinear.header(self.path, "acme"))) for _ in range(2)]
        for t in both: t.start()
        for t in both: t.join()
        self.assertEqual((got, self.kit.count("refresh")), (["Bearer " + self.record()["access"]] * 2, 1))

    def test_who_cannot_write_never_spends_the_refresh_token(self):
        for left in (30, -1):
            with self.subTest(left), mock.patch.object(fc_auth.fcntl, "flock", side_effect=PermissionError):
                old = self.signed_in(left)
                if left > 0:
                    self.assertEqual(fc_signlinear.header(self.path, "acme"), "Bearer " + old["access"])
                else:
                    with self.assertRaisesRegex(OSError, "could not write"):
                        fc_signlinear.header(self.path, "acme")
        self.assertEqual(self.kit.count("refresh"), 0)

    def test_a_command_goes_on_after_its_token_was_refused_and_renewed(self):
        old = self.signed_in()
        self.kit.live.clear()
        self.assertEqual([self.viewer(), self.viewer()], ["Ann Lee"] * 2)
        self.assertEqual((self.kit.count("refresh"), len(self.kit.calls), self.kit.count("graphql")), (1, 3, 0))
        self.assertNotEqual(self.record()["access"], old["access"])
        self.kit.always = 401  # refused again after the renewal: said, not tried without end
        with self.assertRaises(fc_signlinear.TurnedAway):
            self.viewer()
        self.assertEqual((self.kit.count("refresh"), len(self.kit.calls)), (2, 5))

    def test_a_refused_pasted_key_is_sent_once(self):
        fc_config.LINEAR_KEY = "lin_bad"
        with self.assertRaisesRegex(RuntimeError, "^no$"):
            self.viewer()
        self.assertEqual((self.kit.count("graphql"), self.kit.calls), (1, []))

    def test_a_running_command_stops_at_a_lost_sign_in_and_goes_on_with_the_next(self):
        self.signed_in(-1)
        self.kit.refresh_answer = (400, {"error": "invalid_grant"})
        for _ in range(2):
            with self.assertRaisesRegex(fc_signlinear.SignInNeeded, "compose workspace connect acme --linear"):
                self.viewer()
        auth = fc_auth.read_auth(self.path)
        self.assertEqual((self.kit.count("refresh"), self.kit.count("graphql"), self.kit.calls, fc_signlinear.token(auth, "acme")), (1, 0, [], None))  # None for a command that starts now
        self.assertTrue(fc_linear.linear_ready())  # this one goes on asking, so a step fails instead of passing unseen, and a new sign-in counts
        self.assertIn("sign in again", fc_config.needs_linear_key("sync"))
        with mock.patch.object(fc_config, "CONFIG_PATH", self.path.with_name("config.json")):
            fc_config.CONFIG_PATH.write_text('{"workspace": "acme"}')
            self.assertTrue(fc_hooks.linear_key_set())  # the guard still holds the connector back: it has an account of its own, maybe of another Linear
        with mock.patch.object(fc_reroute.fc_tasks, "load_tasks", return_value=[{"id": "001", "linear": "X-1"}]), mock.patch.object(fc_reroute.fc_tasks, "linear_cache", return_value={}), \
                mock.patch.object(fc_reroute.fc_worktree, "stack_order", return_value=["t-001"]), mock.patch.object(fc_reroute.fc_worktree, "task_prefix", return_value="t-"), \
                mock.patch.object(fc_reroute.fc_ledger, "run_id", return_value="r"), redirect_stdout(io.StringIO()):
            proj = self.path.parent
            (proj / "results").mkdir(); (proj / "results" / "001.json").write_text('{"status": "passed"}')
            raised, failed = fc_reroute.after_round(proj, proj, "main")
        self.assertIn("sign in again", failed["001"])  # what verify fails on
        self.assertEqual((raised, self.kit.count("graphql")), ([], 0))
        fc_auth.set_key(self.path, "acme", "linear", "lin_pasted")
        with self.assertRaisesRegex(RuntimeError, "uses a pasted Linear key now, so run the command again"):
            self.viewer()
        self.run_it(fc_signlinear.connect)
        self.assertEqual((self.viewer(), self.kit.count("graphql")), ("Ann Lee", 0))

    def test_a_running_command_stays_with_the_workspace_it_began_with(self):
        self.kit.live.add("lin_default")
        self.signed_in()
        self.run_it(fc_signlinear.disconnect)
        for _ in range(2):
            with self.assertRaisesRegex(fc_signlinear.SignInNeeded, "Workspace acme is not connected"):
                self.viewer()
        self.assertEqual((self.kit.count("graphql"), self.kit.calls), (0, []))
        fc_config.LINEAR_KEY = fc_signlinear.token(fc_auth.read_auth(self.path), "acme")  # a command that starts now
        self.assertEqual(self.viewer(), "Ann Lee")
        with fc_auth.change(self.path) as auth:
            auth["workspaces"]["default"] = {"linear": "lin_other"}
        self.assertEqual(self.viewer(), "Ann Lee")  # a pasted key stays the one it began with
        self.run_it(fc_signlinear.connect)
        self.kit.calls = []
        self.assertEqual((self.viewer(), self.kit.count("graphql"), self.kit.calls), ("Ann Lee", 3, []))  # its own workspace's sign-in counts from the next command

    def test_a_sign_in_with_no_refresh_token_is_used_to_its_end(self):
        old = self.signed_in(30, refresh=None)
        self.assertEqual(fc_signlinear.header(self.path, "acme"), "Bearer " + old["access"])
        self.signed_in(-1, refresh=None)
        with self.assertRaises(fc_signlinear.SignInNeeded):
            fc_signlinear.header(self.path, "acme")
        self.assertEqual((self.kit.count("refresh"), "lost_at" in self.record()), (0, True))

    def test_a_renewal_that_cannot_be_saved_asks_for_a_new_sign_in(self):
        self.signed_in(30)
        with mock.patch.object(fc_auth, "write_auth", side_effect=OSError("disk full")), self.assertRaises(fc_signlinear.SignInNeeded) as e:
            fc_signlinear.header(self.path, "acme")
        self.assertRegex(str(e.exception), "could not be saved.*compose workspace connect acme --linear$")
        self.assertFalse([a for a in self.kit.live if a.split()[-1] in str(e.exception)])

    def test_the_end_of_the_process_waits_for_a_renewal(self):
        """In a process of its own: the caller gives up and ends while Linear is still answering."""
        self.signed_in(-1)
        self.kit.slow = 0.1  # a second for the whole answer
        code = ("import sys, threading, time; sys.path.insert(0, sys.argv[1]); import fc_signin, fc_signlinear; fc_signin.LOCAL = sys.argv[2]\n"
                "threading.Thread(target=fc_signlinear.header, args=(sys.argv[3], 'acme'), daemon=True).start(); time.sleep(0.3)")
        subprocess.run([sys.executable, "-c", code, str(Path(fc_signlinear.__file__).parent), self.kit.url, str(self.path)], check=True, timeout=30)
        self.assertEqual(self.kit.count("refresh"), 1)
        self.assertIn("Bearer " + self.record()["access"], self.kit.live)
        self.assertIn(self.record()["refresh"], self.kit.refreshes)

    def test_a_redirect_gets_no_token(self):
        class Elsewhere(http.server.BaseHTTPRequestHandler):
            def do_POST(self): self.rfile.read(int(self.headers["Content-Length"])); self.send_response(302); self.send_header("Location", there + "/x"); self.end_headers()
            def do_GET(self): got.append(self.headers.get("Authorization")); self.send_response(204); self.end_headers()
            def log_message(self, *a): pass
        got, server = [], http.server.HTTPServer(("127.0.0.1", 0), Elsewhere)
        there = f"http://127.0.0.1:{server.server_address[1]}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        with mock.patch.dict(os.environ, {"LINEAR_URL": there}):
            fc_signlinear.post("Bearer x", "{ viewer { id } }", {}).close()
        self.assertEqual(got, [None])

    def test_a_registration_no_sign_in_uses_is_kept_only_with_a_finished_one(self):
        self.signed_in(lost_at=1, access=None, refresh=None)
        sign_in = fc_signin.sign_in
        with mock.patch.object(fc_signin, "sign_in", side_effect=lambda *a: sign_in(*a, seconds=0.1)), mock.patch.object(self.browser, "does", "away"):
            self.assertIn("in time", self.run_it(fc_signlinear.connect))
        self.assertEqual((self.record().get("client_id"), self.record()["lost_at"]), (None, 1))
        self.run_it(fc_signlinear.connect)
        self.assertIn(self.record()["client_id"], self.kit.clients)

    def test_disconnect_deletes_before_it_revokes_and_ends_a_key_left_beside(self):
        old, seen = self.signed_in(), []
        with fc_auth.change(self.path) as auth:
            auth["workspaces"]["acme"] = {"linear": "lin_beside"}
        ask = fc_signin.request
        with mock.patch.object(fc_signin, "request", side_effect=lambda url, form, seconds: (seen.append((form["token"], seconds, self.record())), ask(url, form=form))[1]):
            self.assertRegex(self.run_it(fc_signlinear.disconnect), "^Signed workspace acme out of Linear. It uses the default")
        self.assertEqual(seen, [(old["refresh"], 5, None), (old["access"], 5, None)])
        self.assertEqual(fc_auth.read_auth(self.path)["workspaces"], {"default": {"linear": "lin_default"}, "acme": {}})
        self.assertIn("uses the default workspace's, so nothing", self.run_it(fc_signlinear.disconnect))

    def test_what_a_sign_in_read_is_deleted_wherever_it_ends(self):
        run = lambda *name, **more: lambda path, ws: fc_config.cmd_workspace(SimpleNamespace(name=name[0], target=ws, **more))
        config = self.path.with_name("config.json")
        stored = lambda ws: self.path.parent / "linear-issues" / f"{fc_linearstore._short(ws)}-p.json"
        with mock.patch.object(fc_config, "CONFIG_PATH", config), mock.patch.object(fc_config, "read_key", return_value="lin_new"):
            for what, end in {"another sign-in": fc_signlinear.connect, "disconnect": fc_signlinear.disconnect, "a key": run("key", linear=True), "a key in setup": lambda path, ws: fc_keys.save_key("linear", "lin_new", ws, None),
                              "remove": run("remove")}.items():
                with self.subTest(what):
                    config.write_text('{"workspaces": {"acme": {}}}')
                    old = self.signed_in()
                    stored("acme").parent.mkdir(exist_ok=True)
                    for ws in ("acme", "other"):
                        stored(ws).write_text("{}")
                    fc_lineartools.keep(self.path, "acme", at=1)
                    printed = Path.home() / ".compose" / "linear-get" / "a-b.json"  # what `linear get` keeps for half a minute
                    printed.parent.mkdir(parents=True, exist_ok=True)
                    printed.write_text("{}")
                    drop, held = fc_linearstore.drop, []
                    with mock.patch.object(fc_linearstore, "drop", side_effect=lambda *a: (held.append((self.record() or {}).get("access")), drop(*a))):
                        self.run_it(end)
                    self.assertFalse(printed.exists())
                    self.assertEqual((len(held), old["access"] in held), (1, False))  # after auth.json was changed
                    self.assertEqual((stored("acme").exists(), stored("other").exists(), fc_signlinear.tools_file(self.path, "acme").exists()), (False, True, False))

    def test_a_key_that_works_takes_a_sign_ins_place_and_is_asked_about_by_its_own_door(self):
        config = self.path.with_name("config.json")
        config.write_text('{"workspace": "acme", "workspaces": {"acme": {}}}')
        stored = self.path.parent / "linear-issues" / f"{fc_linearstore._short('acme')}-p.json"
        stored.parent.mkdir()
        printed = Path.home() / ".compose" / "linear-get" / "a-b.json"
        printed.parent.mkdir(parents=True, exist_ok=True)
        def give(key):
            stdin = io.TextIOWrapper(io.BytesIO(key.encode()))
            with mock.patch.object(sys, "stdin", stdin), redirect_stdout(io.StringIO()), mock.patch("sys.stderr", io.StringIO()):
                fc_key.cmd_key(SimpleNamespace(kind=["linear"]))
        with mock.patch.object(fc_config, "CONFIG_PATH", config), mock.patch.dict(os.environ, {"COMPOSE_NO_PREFLIGHT": "1"}):
            self.signed_in()
            for f in (stored, printed):
                f.write_text("{}")
            left = lambda: [f.exists() for f in (stored, printed, fc_signlinear.tools_file(self.path, "acme"))] + [bool(self.record())]
            with self.assertRaisesRegex(SystemExit, "Linear turned this key away. Nothing was saved"):
                give("lin_bad")
            self.assertEqual(left(), [True] * 4)
            ended = fc_auth.read_auth(self.path)
            ended["oauth"]["acme"]["linear"] = {"client_id": "c", "lost_at": 1}  # the likeliest moment to paste a key
            fc_auth.write_auth(self.path, ended)
            self.kit.live.add("lin_new")
            give("lin_new")
            self.assertEqual(left(), [False] * 4)
        self.assertEqual((self.kit.count("graphql"), self.kit.calls), (2, []))  # never through the sign-in's door
        fc_config.LINEAR_KEY = fc_signlinear.token(fc_auth.read_auth(self.path), "acme")
        self.assertEqual((self.viewer(), self.kit.count("graphql"), self.kit.calls), ("Ann Lee", 3, []))

    def test_a_key_in_a_keys_place_deletes_no_file(self):
        fc_signlinear.tools_file(self.path, "acme").unlink()
        printed = Path.home() / ".compose" / "linear-get" / "a-b.json"
        printed.parent.mkdir(parents=True, exist_ok=True)
        printed.write_text("{}")
        fc_signlinear.set_key(self.path, "acme", "linear", "lin_new")
        self.assertTrue(printed.exists())

    def both_signed_in(self):
        """acme signed in to both services, with what each keeps beside auth.json; (OpenRouter's stand-in, its key)."""
        other = oauth_kit.OpenRouter(); self.addCleanup(other.close)
        self.signed_in()
        fc_auth.set_key(self.path, "acme", "openrouter", "sk-first")
        with fc_auth.change(self.path) as auth:
            fc_auth.mark_browser(auth, "acme", "openrouter")
        self.path.with_name("openrouter.key").write_text("sk-first")
        return other, "sk-first"

    def test_what_happens_to_one_service_leaves_the_other_as_it_was(self):
        other, key = self.both_signed_in()
        whole, tools, copy = self.path.read_text(), fc_signlinear.tools_file(self.path, "acme"), self.path.with_name("openrouter.key")
        def now(kind):
            auth = fc_auth.read_auth(self.path)
            return [auth[part]["acme"].get(kind) for part in ("workspaces", "oauth")], (tools if kind == "linear" else copy).exists()
        def stop(answer):
            def run(*a):
                for _ in range(2):  # the second comes while the first one's way out is still running, and changes nothing
                    signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
                    time.sleep(0.2)
                return answer(*a)
            return run
        def command(kind, action):
            if kind == "linear":
                return fc_signlinear.command(action, self.path, "acme", True)
            with mock.patch.object(fc_signin, "LOCAL", other.url), mock.patch.object(fc_signopenrouter, "PAGE", other.url + "/authorize"), \
                    mock.patch.object(fc_signopenrouter, "EXCHANGE", other.url + "/api/v1/auth/keys"):
                fc_signlinear.command(action, self.path, "acme", False)
        for kind, beside in (("linear", "openrouter"), ("openrouter", "linear")):
            for what in ("interrupted", "disconnected", "key pasted", "signed in again"):
                self.path.write_text(whole); copy.write_text(key); fc_lineartools.keep(self.path, "acme", at=time.time())
                mine, others, said = now(kind), now(beside), ""
                with self.subTest(kind=kind, what=what), redirect_stdout(io.StringIO()) as out, redirect_stderr(out):
                    if what == "interrupted":
                        revoked = self.kit.count("revoke")
                        with mock.patch.object(other, "answer", stop(other.answer)), mock.patch.object(self.kit, "answers", {"GetCurrentUser": stop(lambda a: self.ME)}), \
                                self.assertRaises((KeyboardInterrupt, SystemExit)):
                            command(kind, "connect")
                        self.assertEqual(self.kit.count("revoke") - revoked, 2 if kind == "linear" else 0)
                    elif what == "key pasted":
                        said = fc_keys.save_key(kind, "pasted", "acme", self.path.with_name("none"))
                    else:
                        command(kind, "connect" if what == "signed in again" else "disconnect")
                    self.assertEqual((now(beside), now(kind) == mine), (others, what == "interrupted"))
                    if what in ("disconnected", "key pasted"):
                        self.assertEqual((now(kind)[0], "at OpenRouter" in said + out.getvalue()), (["pasted" if said else None, None], kind == "openrouter"))
                        self.assertFalse(kind == "linear" and tools.exists())

    def test_two_processes_that_store_at_once_keep_both_sign_ins_and_openrouters_loads_none_of_linears_door(self):
        other, _ = self.both_signed_in()
        old, write, root, started = self.record(), fc_auth.write_auth, Path(__file__).resolve().parents[1], []
        self.path.with_name("config.json").write_text('{"workspace": "acme", "workspaces": {"acme": {}}}')
        code = ("import sys; sys.path[:0] = sys.argv[1:3]; url, path, how = sys.argv[3:]; import compose, oauth_kit, fc_signin, fc_signopenrouter as o\n"
                "fc_signin.LOCAL, fc_signin.PORT, fc_signin.open_page, o.PAGE, o.EXCHANGE = url, 0, oauth_kit.Browser(), url + '/authorize', url + '/api/v1/auth/keys'\n"
                "sys.argv = ['compose', 'workspace', how, 'acme']; o.connect(path, 'acme') if how == 'alone' else compose.main()\n"
                "print([m for m in ('fc_linearmcp', 'fc_lineartools', 'fc_lineardoor', 'fc_linearstore', 'fc_linearagent') if m in sys.modules])")
        def run(how):
            return subprocess.Popen([sys.executable, "-c", code, str(root / "bin"), str(root / "tests"), other.url, str(self.path), how], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    env={**os.environ, "COMPOSE_CONFIG": str(self.path.with_name("config.json"))})
        def slow(*a):  # Linear's sign-in is being stored: OpenRouter's has its key, and would store it now
            if not started:
                started.append(run("alone"))
                until = time.monotonic() + 20
                while not other.made and time.monotonic() < until: time.sleep(0.02)
                time.sleep(0.5)
            write(*a)
        with mock.patch.object(fc_auth, "write_auth", slow):
            self.assertIn("Connected Linear workspace", self.run_it(fc_signlinear.connect))
        said = [started[0].communicate(timeout=30)[0]]
        auth = fc_auth.read_auth(self.path)
        self.assertNotEqual(self.record()["access"], old["access"])
        self.assertEqual((auth["workspaces"], fc_auth.browser_key(auth, "acme", "openrouter")), ({"default": {"linear": "lin_default"}, "acme": {"openrouter": other.made[0]}}, "acme"))
        said += [run(how).communicate(timeout=30)[0] for how in ("connect", "disconnect")]
        self.assertEqual([s.splitlines()[-1] for s in said], ["[]"] * 3)
        self.assertEqual((fc_auth.read_auth(self.path)["oauth"]["acme"], len(other.made)), ({"linear": auth["oauth"]["acme"]["linear"]}, 2))

    def test_a_damaged_file_is_one_sentence(self):
        for text in ("[]", '{"workspaces": []}', '{"oauth": {"acme": {"linear": "x"}}}', "[" * 200000):
            for action in ("connect", "disconnect"):
                with self.subTest(text=text[:40], action=action), self.assertRaisesRegex(SystemExit, "not damaged"):
                    self.path.write_text(text)
                    fc_signlinear.command(action, self.path, "acme", True)
