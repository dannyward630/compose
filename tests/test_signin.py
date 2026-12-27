import hermetic  # first: no test sees the real home
import os, socket, sys, unittest
import urllib.parse
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_signin
import oauth_kit


class SignIn(unittest.TestCase):
    def sign_in(self, does="yes", finish=lambda *a: a, openrouter=False, **kw):
        self.kit, self.browser = oauth_kit.use(self, fc_signin, does)
        def address(back, state, challenge):
            q = {"state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
            if openrouter:
                return f"{self.kit.url}/auth?" + urllib.parse.urlencode({**q, "callback_url": back})
            _, client = fc_signin.request(self.kit.metadata["registration_endpoint"], body={"redirect_uris": [back]})
            self.client = client["client_id"]
            return self.kit.metadata["authorization_endpoint"] + "?" + urllib.parse.urlencode(
                {**q, "redirect_uri": back, "client_id": self.client, "response_type": "code"})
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
        self.assertNotEqual(self.sign_in("strays", host="localhost")[0], "x")
        self.assertEqual([p[0] for p in self.browser.done()], [400, 400, 400, 403, 404, 405, 200])

    def test_a_no_with_or_without_a_state_ends_it(self):
        for openrouter in (False, True):
            with self.subTest(openrouter=openrouter), self.assertRaisesRegex(fc_signin.NotConnected, "was not allowed, so"):
                self.sign_in("no", openrouter=openrouter)
            self.assertEqual([p[0] for p in self.browser.done()], [500])

    def test_no_answer_and_a_ctrl_c_close_the_listener(self):
        with self.assertRaisesRegex(fc_signin.NotConnected, "in time"):
            self.sign_in("away", seconds=0.1)
        self.closed()
        with self.assertRaises(KeyboardInterrupt):
            self.sign_in(finish=mock.Mock(side_effect=KeyboardInterrupt))
        self.assertEqual([p[0] for p in self.browser.done()], [500])  # nothing was saved, and the page says that
        self.closed()

    def test_a_taken_port_gives_another(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0)); s.listen()
            with mock.patch.object(fc_signin, "PORT", s.getsockname()[1]):
                servers = fc_signin._listen(fc_signin._Turn("s"))
            for x in servers:
                self.addCleanup(x.server_close); self.addCleanup(x.shutdown)
            self.assertNotEqual(servers[0].server_address[1], s.getsockname()[1])

    def test_what_may_be_shown_of_a_reply(self):
        self.assertEqual([fc_signin.plain(t) for t in ("Ann\x1b[31m\nLee\u202e", "\u5c71\u7530\u3000\u592a", "x" * 99, None)], ["Ann[31m Lee", "\u5c71\u7530 \u592a", "x" * 80, ""])
        self.assertEqual([fc_signin.error_word(w) for w in ("invalid_grant", "sk-or-1", "a" * 41, "ok\n", {})], ["invalid_grant", "", "", "", ""])


class Request(unittest.TestCase):
    def test_only_https_to_public_addresses_is_asked(self):
        for url, addresses, proxy, asked in (("https://a.test/x", ["8.8.8.8", "2606:4700::1"], {}, True), ("https://a.test/x", ["8.8.8.8", "10.0.0.1"], {}, False),
                                             ("https://a.test/x", ["::1"], {}, False), ("http://a.test/x", ["8.8.8.8"], {}, False),
                                             ("https://a.test/x", ["10.0.0.1"], {"https": "http://proxy.test"}, True)):
            with self.subTest(url=url, addresses=addresses, proxy=proxy), mock.patch.object(fc_signin.urllib.request, "build_opener") as opener, \
                    mock.patch.object(fc_signin.urllib.request, "getproxies", return_value=proxy), mock.patch.object(fc_signin.urllib.request, "proxy_bypass", return_value=False), \
                    mock.patch.object(fc_signin.socket, "getaddrinfo", return_value=[(0, 0, 0, "", (a, 443)) for a in addresses]):
                opener.return_value.open.side_effect = OSError
                self.assertEqual(fc_signin.request(url), (None, {}))
                self.assertEqual(opener.called, asked)

    def test_a_redirect_a_long_a_slow_and_no_answer(self):
        kit, _ = oauth_kit.use(self, fc_signin)
        meta = kit.url + "/.well-known/oauth-authorization-server"
        self.assertEqual(fc_signin.request(meta), (200, kit.metadata))
        page = {"callback_url": kit.url + "/callback", "state": "s", "code_challenge": "c", "code_challenge_method": "S256"}
        self.assertEqual(fc_signin.request(f"{kit.url}/auth?{urllib.parse.urlencode(page)}"), (302, {}))
        with mock.patch.object(fc_signin, "BODY_LIMIT", 50):
            self.assertEqual(fc_signin.request(meta), (None, {}))
        kit.slow = 0.1  # each byte in time, the whole not
        self.assertEqual(fc_signin.request(kit.url + "/graphql", body={}, seconds=0.4), (None, {}))
        kit.close()
        self.assertEqual(fc_signin.request(meta), (None, {}))
