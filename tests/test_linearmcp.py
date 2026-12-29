import hermetic  # first: no test sees the real home
import io, json, os, subprocess, sys, threading, time, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_auth, fc_linearmcp, fc_linearwait, fc_pace, fc_signin, fc_signlinear
import linear_agent_kit, oauth_kit


class Server(unittest.TestCase):
    def setUp(self):
        self.kit, _ = oauth_kit.use(self, fc_signin)
        self.token = self.kit.tokens()[1]["access_token"]
        self.server = fc_linearmcp.Server(self.kit.url + "/mcp", "Bearer " + self.token)

    def trouble(self, do):
        """(status, code) of what `do` raised, whose text holds nothing of a request or a reply."""
        with self.assertRaises(fc_linearmcp.Trouble) as e:
            do()
        self.assertNotRegex(str(e.exception), f"{self.token}|not for|invalid_token")
        self.text, self.reason = str(e.exception), e.exception.reason
        return e.exception.status, e.exception.code

    def test_a_session_from_the_handshake_to_its_end(self):
        for self.kit.stream in (False, True):
            with self.subTest(stream=self.kit.stream):
                self.kit.calls.clear()
                self.assertEqual(self.server.start()["serverInfo"]["name"], "Linear")
                self.assertEqual(self.server.tools(), self.kit.tools[0] + self.kit.tools[1])
                self.server.close()
                self.assertEqual([m for m, _, _ in self.kit.calls], ["initialize", "notifications/initialized", "tools/list", "tools/list", "DELETE"])
                self.assertEqual([(h["Mcp-Session-Id"], h["MCP-Protocol-Version"]) for _, h, _ in self.kit.calls], [(None, None)] + [(self.kit.session, "2025-06-18")] * 4)
                self.assertEqual({h["Accept"] for _, h, _ in self.kit.calls}, {"application/json, text/event-stream"})

    def test_a_cursor_seen_before_ends_the_list(self):
        self.server.start()
        for self.kit.last, end in (({}, "no cursor"), ({"nextCursor": ""}, "a cursor seen before"), ({"nextCursor": 5}, "a cursor that is no string"), ({"nextCursor": None}, "a null cursor")):
            self.assertEqual((len(self.server.tools()), self.server.end), (2, end))

    def test_a_lost_a_late_and_a_long_answer(self):
        self.server.start()
        self.kit.stream, self.kit.cut = True, "tools/list"
        self.assertEqual(self.trouble(self.server.tools), (200, None))
        self.assertIn("the answer was lost", self.text)
        self.kit.cut = None
        for self.kit.stream in (False, True):
            with self.subTest(stream=self.kit.stream), mock.patch.object(fc_linearmcp, "LIMIT", 60):
                self.trouble(self.server.tools)
                self.assertIn("too long", self.text)
            with self.subTest(stream=self.kit.stream), mock.patch.object(fc_linearmcp, "SECONDS", 0.4), mock.patch.object(self.kit, "slow", 0.1):  # each byte in time, the whole not
                self.trouble(self.server.tools)
                self.assertIn("the answer was lost", self.text)

    def test_a_refusal_is_a_status_and_a_code(self):
        self.server.start()
        self.assertEqual(self.trouble(lambda: self.server.request("no/such")), (200, -32601))
        for status in (503, 302):  # the stand-in names another address with it
            self.kit.refuse = {"tools/list": status}
            self.assertEqual(self.trouble(self.server.tools), (status, -32000))
        self.assertEqual(self.kit.count("metadata"), 0)
        self.kit.live.clear()
        self.assertEqual(self.trouble(self.server.start), (401, None))

    def test_a_byte_order_mark_a_null_id_and_no_json(self):
        self.server.start()
        for self.kit.stream in (False, True):
            wrap = (lambda text: b"\xef\xbb\xbfdata: " + text + b"\n\n") if self.kit.stream else (lambda text: b"\xef\xbb\xbf" + text)
            with self.subTest(stream=self.kit.stream):
                self.kit.raw = {"x": wrap(b'{"id": %d, "result": {}}' % (self.server.last + 1))}
                self.assertEqual(self.server.request("x"), {})
                self.kit.raw = {"x": wrap(b'{"id": null, "error": {"code": -32700}}')}
                self.assertEqual((self.trouble(lambda: self.server.request("x")), self.reason), ((200, -32700), "error with a null id"))
                self.kit.raw = {"x": b"<html>"}
                self.trouble(lambda: self.server.request("x"))
                self.assertEqual(self.reason, "lost" if self.kit.stream else "not JSON")

    def test_a_handshake_without_a_usable_session_or_version(self):
        self.kit.raw = {"initialize": b'{"id": 1, "result": {"protocolVersion": "1999-01-01"}}'}
        self.trouble(self.server.start)
        self.assertEqual((self.reason, self.server.said["protocolVersion"]), ("unknown version", "1999-01-01"))
        with mock.patch.object(oauth_kit.secrets, "token_hex", return_value=""):
            self.kit.raw = {}
            with self.assertRaises(fc_linearmcp.Trouble):  # the stand-in wants its id; none was sent
                self.server.start()
        self.assertNotIn("Mcp-Session-Id", self.kit.calls[-1][1])

    def test_the_deadline_of_the_whole_use(self):
        self.server.until = 0
        self.trouble(self.server.start)
        self.assertEqual((self.reason, self.kit.calls), ("out of time", []))

    def test_a_tool_is_called_without_a_handshake_and_its_object_is_read(self):
        text = lambda t: {"content": [{"type": "image"}, {"type": "text", "text": t}]}
        for got, value, reason in (({"structuredContent": {"a": 1}, **text('{"b": 1}')}, {"a": 1}, None), (text('{"b": 1}'), {"b": 1}, None), (text("Done."), None, "no object"),
                                   (text("[1]"), None, "no object"), ({"isError": True, "structuredContent": {}}, None, "the tool failed"), ("not for you", None, "refused")):
            with self.subTest(got=got):
                self.kit.tool = lambda name, arguments: got if (name, arguments) == ("X", {"n": 1}) else None
                if reason:
                    self.assertEqual(self.trouble(lambda: self.server.call("X", {"n": 1}))[1], -32602 if reason == "refused" else None)
                    self.assertEqual(self.reason, reason)
                else:
                    self.assertEqual(self.server.call("X", {"n": 1}), value)
        self.assertEqual({m for m, _, _ in self.kit.calls}, {"tools/call"})

    def test_only_https_is_spoken(self):
        for url in ("http://mcp.example/mcp", self.kit.url + "0/mcp"):
            with self.assertRaises(ValueError):
                fc_linearmcp.Server(url, "Bearer x")


READ, WRITE = ("ListTeams", {"limit": 5}, False), ("PostComment", {"body": "b", "target": {"type": "Issue", "id": "ENG-1"}}, True)
LOST = ("cut", "hang up", 503)


class Door(unittest.TestCase):
    """call() and tools() against the stand-in, which takes only what the real list's schemas take."""
    def setUp(self):
        self.kit, self.path = linear_agent_kit.use(self, fc_auth, fc_signin, fc_signlinear)
        self.kit.answers = {"ListTeams": {"teams": []}, "PostComment": {"id": "c1"}}
        self.stored = fc_auth.read_auth(self.path)
        self.said = io.StringIO()
        for p in (mock.patch.object(fc_linearwait, "TRANSIENT_WAITS", (0, 0, 0.01)), mock.patch.object(sys, "stderr", self.said)):
            p.start(); self.addCleanup(p.stop)

    def call(self, what=READ, seconds=20):
        """What the call gives, or the error it raises, whose text holds no token. The stand-in's records start anew."""
        self.kit.calls, self.kit.ran = [], []
        try:
            return fc_linearmcp.call(self.path, "acme", *what, time.monotonic() + seconds)
        except Exception as e:  # noqa: BLE001  the test looks at it
            for secret in [a.split()[-1] for a in self.kit.live] + [self.stored["oauth"]["acme"]["linear"]["access"]]:
                self.assertNotIn(secret, str(e) + self.said.getvalue())
            return e

    def test_an_answer_is_one_request_and_a_refusal_or_a_change_is_told_apart(self):
        token = self.stored["oauth"]["acme"]["linear"]["access"]
        for answer, tool, arguments, gives, text in (
                ({"teams": [1]}, "ListTeams", {}, dict, None), ({"content": [{"type": "text", "text": '{"a": 1}'}]}, "ListTeams", {}, dict, None),
                (f"No\n such {token} team" + "x" * 400, "ListTeams", {}, fc_linearmcp.Refused, "No such <redacted> teamx"), ('{"message": "Too long"}', "ListTeams", {}, fc_linearmcp.Refused, "Too long"),
                ({}, "ListTeams", {"team": 1}, fc_linearmcp.Changed, "Update compose"), ({}, "ListTeams", {"limit": "5"}, fc_linearmcp.Refused, "expected integer"),
                ({}, "GoneTool", {}, fc_linearmcp.Changed, "Update compose"), ({"content": []}, "ListTeams", {}, RuntimeError, "cannot use")):
            with self.subTest(tool=tool, arguments=arguments, text=text):
                self.kit.answers["ListTeams"] = answer
                got = self.call((tool, arguments, False))
                self.assertIs(type(got), gives)
                self.assertEqual([m for m, _, _ in self.kit.calls], ["tools/call"])
                if text:
                    self.assertIn(text, str(got))
                    self.assertLessEqual(len(str(got)), 300)
        self.kit.answers["PostComment"] = {"content": []}  # it ran, and its answer says nothing
        self.assertRegex(str(self.call(WRITE)), "may still have gone through")

    def test_a_refused_token_is_renewed_once_and_a_write_sent_once_more(self):
        self.kit.faults = [401]
        self.assertEqual(self.call(WRITE), {"id": "c1"})
        self.assertEqual((len(self.kit.calls), len(self.kit.ran), self.kit.count("refresh")), (2, 1, 1))
        self.assertEqual(len({h["Authorization"] for _, h, _ in self.kit.calls}), 2)
        self.kit.always = 401
        got = self.call(WRITE)
        self.assertRegex(str(got), "just renewed")
        self.assertEqual((type(got), len(self.kit.calls), self.kit.count("refresh")), (RuntimeError, 2, 2))
        self.assertTrue(fc_auth.read_auth(self.path)["oauth"]["acme"]["linear"]["access"])  # the sign-in is kept
        self.kit.refresh_answer = (400, {"error": "invalid_grant"})
        self.assertIsInstance(self.call(), fc_signlinear.SignInNeeded)
        self.assertEqual(len(self.kit.calls), 1)

    def test_a_key_pasted_since_is_never_sent_here(self):
        fc_auth.set_key(self.path, "acme", "linear", "lin_pasted")
        self.assertIn("pasted Linear key", str(self.call()))
        self.assertEqual(self.kit.calls, [])

    def test_a_rate_limit_holds_every_process_under_a_name_of_its_own_and_the_call_runs_again(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("COMPOSE_NO_PACE")
            self.kit.faults = [(429, {"Retry-After": "1"})]
            start = time.monotonic()
            self.assertEqual(self.call(WRITE), {"id": "c1"})
            self.assertGreaterEqual(time.monotonic() - start, 1)
            self.assertEqual((len(self.kit.calls), len(self.kit.ran)), (2, 1))
            self.kit.faults = [(429, {"Retry-After": "250"})]
            self.assertIsInstance(self.call(), fc_linearwait.LinearBusy)
            self.assertGreater(fc_pace.claim("linear-agent", lambda s, now: (0, 0), 0), 240)
            self.assertEqual(fc_pace.claim("linear", lambda s, now: (0, 0), 0), 0)  # the key's calls go on

    def test_a_read_without_an_answer_is_asked_again_and_a_write_never(self):
        for fault in LOST:
            with self.subTest(fault):
                self.kit.faults = [fault]
                self.assertEqual((self.call(), len(self.kit.calls)), ({"teams": []}, 2))
                self.kit.faults = [fault]
                got = self.call(WRITE)
                self.assertIsInstance(got, OSError)  # what tells a caller that it may have landed (fc_linear_cmd's create)
                self.assertRegex(str(got), "may still have gone through")
                self.assertEqual((len(self.kit.calls), len(self.kit.ran)), (1, 1))
        self.kit.always = 503
        got = self.call()
        self.assertEqual((type(got), str(got), len(self.kit.calls)), (fc_linearwait.LinearNoAnswer, "Linear did not answer a read (HTTP 503) after 4 tries", 4))

    def test_a_write_whose_connection_never_opened_is_tried_once_more(self):
        with mock.patch.object(fc_linearmcp, "_post", side_effect=[fc_linearmcp._NotSent("refused"), (200, {}, {"result": {"structuredContent": {"id": "c1"}}})]) as post:
            self.assertEqual((self.call(WRITE), post.call_count), ({"id": "c1"}, 2))
        self.kit.close()
        with mock.patch.object(fc_linearmcp, "_post", wraps=fc_linearmcp._post) as post:
            got = self.call(WRITE)
            self.assertRegex(str(got), "nothing was sent")
            self.assertEqual((type(got), post.call_count), (RuntimeError, 2))

    def test_nothing_is_sent_or_repeated_once_the_caller_was_told_it_failed(self):
        renewed, header = threading.Event(), fc_signlinear.header
        def late(*a):
            time.sleep(0.4)
            try:
                return header(*a)
            finally:
                renewed.set()
        with mock.patch.object(fc_signlinear, "header", late):
            self.assertRegex(str(self.call(WRITE, 0.2)), "no answer within")
            renewed.wait(5); time.sleep(0.2)
        self.assertEqual(self.kit.calls, [])
        for what in (READ, WRITE):
            self.kit.slow = 0.1  # each byte in time, the whole not
            self.assertRegex(str(self.call(what, 0.3)), "Linear gave no answer|may still have gone through|did not answer a read")
            time.sleep(1)
            self.assertEqual(len(self.kit.ran), 1)

    def test_what_a_person_must_do_is_one_sentence_and_nothing_is_repeated(self):
        scope = {"WWW-Authenticate": 'Bearer error="insufficient_scope", scope="admin"'}
        for fault, text in (((403, {"cf-mitigated": "challenge"}), "network"), ((429, {"x-vercel-mitigated": "deny"}), "network"), ((403, scope), "compose workspace connect acme --linear"),
                            (403, "may not have access"), ((302, {"Location": "/elsewhere"}), "HTTP status 302")):
            with self.subTest(fault):
                self.kit.faults = [fault]
                got = self.call(WRITE)
                self.assertIs(type(got), RuntimeError)
                self.assertIn(text, str(got))
                self.assertEqual((len(self.kit.calls), self.kit.count("refresh")), (1, 0))
        self.kit.answers["PostComment"] = {"resultType": "input_required"}
        self.assertIn("answer from a person", str(self.call(WRITE)))
        self.assertEqual((len(self.kit.calls), fc_auth.read_auth(self.path)), (1, self.stored))

    def test_the_list_has_every_page_and_a_lost_one_is_asked_again(self):
        self.kit.faults = [None, 503]
        self.assertEqual(fc_linearmcp.tools(self.path, "acme"), self.kit.tools[0] + self.kit.tools[1])
        self.assertEqual([m for m, _, _ in self.kit.calls], ["tools/list"] * 3)

    def test_processes_at_once_take_turns_and_renew_once(self):
        """Their sign-in is refused at first: one renews it, and each write runs once."""
        self.kit.live.clear()
        code = ("import json, sys, time; sys.path.insert(0, sys.argv[1]); import fc_linearmcp, fc_signin, fc_signlinear; from pathlib import Path\n"
                "fc_signin.LOCAL = sys.argv[2]; fc_signlinear.MCP = sys.argv[2] + '/mcp'; tool, arguments, write = json.loads(sys.argv[4])\n"
                "print(fc_linearmcp.call(Path(sys.argv[3]), 'acme', tool, {**arguments, 'body': sys.argv[5]}, write, time.monotonic() + 60))")
        env = {k: v for k, v in os.environ.items() if k != "COMPOSE_NO_PACE"}
        start = time.monotonic()
        all_ = [subprocess.Popen([sys.executable, "-c", code, str(Path(fc_linearmcp.__file__).parent), self.kit.url, str(self.path), json.dumps(WRITE), str(n)],
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in range(4)]
        self.assertEqual([p.communicate(timeout=60)[0] for p in all_], ["{'id': 'c1'}\n"] * 4)
        self.assertGreaterEqual(time.monotonic() - start, 3 * fc_linearmcp.SPACING)
        self.assertEqual((sorted(a["body"] for _, a in self.kit.ran), self.kit.count("refresh")), (["0", "1", "2", "3"], 1))


if __name__ == "__main__":
    unittest.main()
