import hermetic  # first: no test sees the real home
import io, json, os, socket, subprocess, sys, time, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_auth, fc_linearmcp, fc_linearwait, fc_pace, fc_signin, fc_signlinear
import linear_agent_kit


READ, WRITE = ("ListTeams", {"limit": 5}, False), ("PostComment", {"body": "b", "target": {"type": "Issue", "id": "3f2b8c1e-9d47-4e6a-8b15-000000000001"}}, True)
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

    def test_an_answer_is_one_request_and_a_refusal_is_what_linear_said(self):
        token = self.stored["oauth"]["acme"]["linear"]["access"]
        for answer, tool, arguments, gives, text in (
                ({"teams": [1]}, "ListTeams", {}, dict, None), ({"content": [{"type": "text", "text": '{"a": 1}'}]}, "ListTeams", {}, dict, None),
                (f"No\n such {token} team" + "x" * 400, "ListTeams", {}, fc_linearmcp.Refused, "No such <redacted> teamx"), ('{"message": "Too long"}', "ListTeams", {}, fc_linearmcp.Refused, "Too long"),
                ({}, "ListTeams", {"team": 1}, fc_linearmcp.Refused, "Unrecognized key"), ({}, "ListTeams", {"limit": "5"}, fc_linearmcp.Refused, "expected integer"),
                ({}, "GoneTool", {}, fc_linearmcp.Refused, "Unknown tool"), ({"content": []}, "ListTeams", {}, RuntimeError, "cannot use")):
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

    def test_a_refusal_that_may_be_about_the_tool_itself_is_suspect(self):
        for code, text, suspect in (
                (None, "Error executing tool RetrieveEntities: Issue ENG-9 not found", False), (None, "Entity not found: Issue", False), (None, "The title is too long.", False), (-32000, "Try later", False),
                (None, "Tool ListTeams does not exist", True), (None, "MCP error -32602: Tool 'ListTeams' not found", True), (None, "No such tool: ListTeams", True), (None, "Unknown field: nmae", True),
                (None, "Invalid arguments: [{\"code\": \"unrecognized_keys\"}]", True), (None, "team: Invalid input: expected string, received undefined", True), (None, "'team' is a required property", True),
                (None, "Property limit is not allowed", True), (-32601, "Method not found", True), (-32601, "", True), (-32602, "no", True), (-32022, "", True), (-32000, "Unsupported protocol version", True)):
            with self.subTest(code=code, text=text):
                self.kit.raw = {} if code is None else {"tools/call": json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": code, "message": text}}).encode()}
                self.kit.answers["ListTeams"] = text
                got = self.call()
                self.assertEqual((type(got), got.tool, got.text, got.suspect), (fc_linearmcp.Refused, "ListTeams", text, suspect))
        self.kit.raw = {"tools/call": b'{"id": "other", "error": {"code": -32000, "message": "Not today"}}'}
        self.kit.faults = [400]
        self.assertEqual(str(self.call()), "Not today")  # whatever its id

    def test_a_refused_token_is_renewed_once_and_a_write_sent_once_more(self):
        self.kit.faults = [401]
        self.assertEqual(self.call(WRITE), {"id": "c1"})
        self.assertEqual((len(self.kit.calls), len(self.kit.ran), self.kit.count("refresh")), (2, 1, 1))
        self.assertEqual(len({h["Authorization"] for _, h, _ in self.kit.calls}), 2)
        self.kit.always = 401
        got = self.call(WRITE)
        self.assertRegex(str(got), "just renewed")
        self.assertEqual((type(got), len(self.kit.calls), self.kit.count("refresh")), (fc_signlinear.TurnedAway, 2, 2))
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
            self.kit.faults = []
            got = self.call()  # the next one, held before it is sent: the factory stops its turn at this kind
            self.assertEqual((type(got), self.kit.calls), (fc_linearwait.LinearBusy, []))
            self.assertRegex(str(got), r"again in about \d+[sm]")
            self.assertGreater(fc_pace.claim("linear-agent", lambda s, now: (0, 0), 0), 240)
            self.assertEqual(fc_pace.claim("linear", lambda s, now: (0, 0), 0), 0)  # the key's calls go on

    def test_a_wait_that_is_no_sensible_number_is_none(self):
        for said in ("inf", "nan", "-5", "9999", "soon", None):
            with self.subTest(said), mock.patch.object(fc_pace, "hold") as hold:
                self.kit.faults = [(429, {"Retry-After": said} if said else {})]
                self.assertIsInstance(self.call(seconds=5), fc_linearwait.LinearBusy)
                hold.assert_called_once_with("linear-agent", 10)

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

    def test_a_lost_write_names_what_to_look_at(self):
        for tool, sent, thing in (("UpdateDocument", {"document": {"id": "d"}}, "the document"), ("UpdateProject", {"project": {"id": "p"}}, "the project"), ("PostComment", WRITE[1], "the issue")):
            self.kit.answers[tool], self.kit.faults = {}, ["cut"]
            with self.subTest(tool):
                self.assertIn(f"so read {thing} before repeating it", str(self.call((tool, sent, True))))

    def test_a_write_whose_connection_never_opened_is_tried_once_more(self):
        """The connection has a limit of its own: one that stays closed leaves time for a second."""
        opened, tries = socket.create_connection, []
        def slow(*a, **kw):
            tries.append(time.monotonic())
            if len(tries) in stuck:
                time.sleep(1)
            return opened(*a, **kw)
        with mock.patch.object(socket, "create_connection", slow), mock.patch.object(fc_linearmcp, "CONNECT_SECONDS", 0.3), mock.patch.dict(os.environ):
            os.environ.pop("COMPOSE_NO_PACE")
            for stuck, gives in (((1,), {"id": "c1"}), ((1, 2), None)):
                tries.clear()
                got = self.call(WRITE)
                time.sleep(1)  # what was given up on goes on by itself, and sends nothing
                self.assertEqual((len(tries), len(self.kit.calls)), (2, 1 if gives else 0))
                self.assertEqual(got, gives) if gives else self.unsent(got)
        self.kit.close()
        self.unsent(self.call(WRITE))

    def test_a_look_right_before_a_write_may_take_longer_than_a_connection(self):
        with mock.patch.object(fc_linearmcp, "CONNECT_SECONDS", 0.3):
            got = fc_linearmcp.call(self.path, "acme", *WRITE, time.monotonic() + 20, before=lambda: time.sleep(0.6))
        self.assertEqual((got, len(self.kit.ran)), ({"id": "c1"}, 1))

    def unsent(self, got):
        self.assertIs(type(got), RuntimeError)
        self.assertRegex(str(got), "Nothing was changed in Linear.$")

    def test_a_sign_in_that_cannot_be_renewed_means_that_nothing_was_sent(self):
        for error in (ConnectionError("Linear did not answer, so its sign-in could not be renewed."), fc_auth.Busy("Busy."), OSError("No.")):
            with self.subTest(error), mock.patch.object(fc_signlinear, "header", side_effect=error):
                self.unsent(self.call(WRITE))
        self.assertEqual(self.kit.calls, [])

    def test_how_it_ends_at_the_time_limit_depends_on_whether_the_body_left(self):
        header = fc_signlinear.header
        def late(*a):
            time.sleep(0.4)
            return header(*a)
        with mock.patch.object(fc_signlinear, "header", late):
            self.unsent(self.call(WRITE, 0.2))
            time.sleep(0.5)
        self.assertEqual(self.kit.calls, [])
        self.kit.slow = 0.1  # each byte in time, the whole not
        for _ in range(3):  # two timers end at the same moment
            got = self.call(WRITE, 0.3)
            self.assertIsInstance(got, OSError)
            self.assertEqual(str(got), "Linear's answer to a write was lost (no answer came in time). It may still have gone through, so read the issue before repeating it")
            got = self.call(READ, 0.3)
            self.assertIsInstance(got, fc_linearwait.LinearNoAnswer)
            self.assertNotIn("write", str(got))
            time.sleep(0.8)
            self.assertEqual(len(self.kit.ran), 1)

    def test_a_sign_in_renewed_while_a_call_waited_for_its_turn_is_the_one_sent(self):
        def turn(*a):
            with fc_auth.change(self.path) as auth:
                auth["oauth"]["acme"]["linear"]["access"] = self.kit.tokens()[1]["access_token"]
        self.kit.live.clear()
        with mock.patch.object(fc_pace, "take", turn):
            self.assertEqual(self.call(), {"teams": []})
        self.assertEqual((len(self.kit.calls), self.kit.count("refresh")), (1, 0))

    def test_a_second_request_takes_a_turn_too(self):
        for faults in ([401], [None]):
            with self.subTest(faults), mock.patch.object(fc_pace, "take") as take:
                self.kit.faults = faults
                self.call(WRITE)
                self.assertEqual(take.call_count, len(self.kit.calls))

    def test_comments_in_a_stream_do_not_stand_for_an_answer(self):
        lines = iter([b": still here\n"] * 99)
        reply = mock.Mock(readline=lambda size: (time.sleep(0.05), next(lines))[1])
        with self.assertRaises(TimeoutError):
            fc_linearmcp.streamed(reply, lambda text: None, 0.2)
        self.assertGreater(len(list(lines)), 80)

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
        self.kit.last = {"nextCursor": ""}  # one seen before ends it
        self.assertEqual(len(fc_linearmcp.tools(self.path, "acme")), 2)

    def test_a_list_that_fails_says_so_in_a_sentence_without_a_write(self):
        with mock.patch.object(self.kit, "tools", [["no tool"], []]), self.assertRaisesRegex(RuntimeError, "^Linear gave a list of tools Compose cannot use.$"):
            fc_linearmcp.tools(self.path, "acme")
        self.kit.slow = 0.1
        with mock.patch.object(fc_linearmcp, "LIST_SECONDS", 0.3), self.assertRaisesRegex(fc_linearwait.LinearNoAnswer, "^Linear did not answer a read"):
            fc_linearmcp.tools(self.path, "acme")

    def test_processes_at_once_take_turns_and_renew_once(self):
        """The first request meets a rate limit, which those that queued before it keep too; then the sign-in is refused, one renews it, and each write runs once."""
        self.kit.live.clear()
        self.kit.faults = [(429, {"Retry-After": "2"})]
        code = ("import json, sys, time; sys.path.insert(0, sys.argv[1]); import fc_linearmcp, fc_signin, fc_signlinear; from pathlib import Path\n"
                "fc_signin.LOCAL = sys.argv[2]; fc_signlinear.MCP = sys.argv[2] + '/mcp'; tool, arguments, write = json.loads(sys.argv[4])\n"
                "print(fc_linearmcp.call(Path(sys.argv[3]), 'acme', tool, {**arguments, 'body': sys.argv[5]}, write, time.monotonic() + 60))")
        env = {k: v for k, v in os.environ.items() if k != "COMPOSE_NO_PACE"}
        all_ = [subprocess.Popen([sys.executable, "-c", code, str(Path(fc_linearmcp.__file__).parent), self.kit.url, str(self.path), json.dumps(WRITE), str(n)],
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in range(4)]
        self.assertEqual([p.communicate(timeout=60)[0] for p in all_], ["{'id': 'c1'}\n"] * 4)
        self.assertGreaterEqual(self.kit.at[1] - self.kit.at[0], 1.9)
        self.assertEqual((sorted(a["body"] for _, a in self.kit.ran), self.kit.count("refresh")), (["0", "1", "2", "3"], 1))


if __name__ == "__main__":
    unittest.main()
