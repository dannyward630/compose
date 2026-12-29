import hermetic  # first: no test sees the real home
import ast, copy, io, json, os, stat, sys, threading, time, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_auth, fc_linearagent as agent, fc_linearmcp, fc_lineartools as tools, fc_linearwait, fc_signin, fc_signlinear
import linear_agent_kit
from linear_agent_kit import TOOLS, misfit, told
ID, TEXT = tools.ID, tools.TEXT


class Expected(unittest.TestCase):
    """What compose sends to Linear's tools, against the list the real server gave."""
    def test_every_example_fits_the_real_list(self):
        self.assertEqual(tools.altered(list(TOOLS.values())), [])
        for tool, examples in tools.EXPECTED.items():
            for e in examples:
                self.assertIsNone(misfit(e, TOOLS[tool]["inputSchema"], TOOLS[tool]["inputSchema"]), tool)

    def test_every_tool_the_door_names_has_an_example(self):
        said = set()
        for f in Path(agent.__file__).parent.glob("fc_linear*.py"):
            for n in ast.walk(ast.parse(f.read_text())):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in TOOLS:
                    said.add(n.value)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("read", "write", "pages") and n.args and isinstance(n.args[0], ast.Constant):
                    said.add(n.args[0].value)
        self.assertEqual(said - set(tools.EXPECTED), set())

    def test_a_call_no_example_tells_of_is_named(self):
        schema, view = TOOLS["ListIssues"]["inputSchema"], {"type": "Project", "projectId": ID}
        examples = [{"view": view, "limit": 50, "skip": 0, "select": {"id": True, "labels": {"limit": 50, "select": {"id": True}}}}, {"view": view, "limit": 50}]
        other = "3f000000-0000-4000-8000-000000000009"
        for sent, known in (({"view": {**view, "projectId": other}, "limit": 50, "skip": 100, "select": {"title": True}}, True), ({"view": view, "limit": 25}, False),
                            ({"view": {"type": "Team", "teamId": ID, "facet": "all"}, "limit": 50}, False), ({"view": view, "limit": 50, "orderBy": "updatedAt"}, False),
                            ({"view": view}, False), ({"view": view, "limit": 50, "select": {"labels": {"limit": 9}}}, False)):
            with self.subTest(sent):
                self.assertEqual(told(sent, examples, schema), known)

    def test_what_counts_as_altered_and_what_does_not(self):
        sent = {"ListIssues": [{"limit": 50, "view": {"type": "Project", "projectId": ID}, "select": {"id": True}}, {"view": {"type": "Team", "teamId": ID, "facet": "all"}}],
                "UpdateIssue": [{"issue": {"id": ID}, "labels": [{"type": "add", "ids": [ID]}], "title": TEXT}, {"issue": {"id": ID}, "priority": 2}],
                "RetrieveEntities": [{"entities": [{"type": "Issue", "id": "ENG-1"}], "selectByType": {"Issue": {"id": True}}}]}
        def look(tool, change):
            listed = copy.deepcopy({n: TOOLS[n] for n in sent})
            change(listed[tool]["inputSchema"], listed)
            with mock.patch.dict(tools.EXPECTED, sent, clear=True):
                return tools.altered(list(listed.values())[::-1])
        def form(schema, kind):
            return next(f for f in schema["properties"]["view"]["oneOf"] if f["properties"]["type"].get("const") == kind)
        labels = lambda s: s["properties"]["labels"]["items"]["anyOf"][0]
        kinds = lambda s: s["properties"]["entities"]["items"]["properties"]["type"]["enum"]
        moved = lambda s: s["$defs"].update(View=s["properties"]["view"]) or s["properties"].update(view={"$ref": "#/$defs/View"})
        for what, tool, change in (
                ("a tool", "ListIssues", lambda s, all: all.pop("ListIssues")),
                ("an input", "ListIssues", lambda s, _: s["properties"].pop("limit")),
                ("a form's input", "ListIssues", lambda s, _: form(s, "Project")["properties"].pop("projectId")),
                ("a constant", "ListIssues", lambda s, _: form(s, "Project")["properties"]["type"].update(const="Projects")),
                ("a value", "ListIssues", lambda s, _: form(s, "Team")["properties"]["facet"]["enum"].remove("all")),
                ("a nested input the server would drop without a word", "UpdateIssue", lambda s, _: labels(s).update(properties={"type": {}, "names": {}}, required=[])),
                ("a value in a list", "RetrieveEntities", lambda s, _: kinds(s).remove("Issue")),
                ("a name that is a value", "RetrieveEntities", lambda s, _: s["properties"]["selectByType"]["propertyNames"]["enum"].remove("Issue")),
                ("an input forbidden", "ListIssues", lambda s, _: s["properties"].update(limit={"not": {}})),
                ("a lower limit", "ListIssues", lambda s, _: s["properties"].update(limit={"type": "integer", "maximum": 25})),
                ("another type", "UpdateIssue", lambda s, _: s["properties"].update(title={"type": "object"})),
                ("a value behind a reference", "ListIssues", lambda s, _: form(s, "Project")["properties"]["type"].update(const="Projects") or moved(s)),
                ("a required input not sent", "ListIssues", lambda s, _: s.update(required=["view", "why"])),
                ("a required input not always sent", "UpdateIssue", lambda s, _: s.update(required=["issue", "title"])),
                ("a required input only another form sends", "ListIssues", lambda s, _: form(s, "Project")["required"].append("facet"))):
            with self.subTest(what):
                self.assertEqual(look(tool, change), [tool])
        for what, change in (("nothing", lambda s, _: None), ("words, an optional input, a new tool", lambda s, all: (s.update(description="x"), s["properties"].update(more={"type": "string"}), all.update(New={"name": "New", "inputSchema": {}}))),
                             ("a form moved behind a reference", lambda s, _: moved(s)), ("another order", lambda s, _: s["properties"]["view"]["oneOf"].reverse()),
                             ("required what is always sent", lambda s, _: s.update(required=["view"])), ("a reference to nowhere", lambda s, _: s["properties"].update(view={"$ref": "#/elsewhere/View"}))):
            with self.subTest(what):
                self.assertEqual(look("ListIssues", change), [])
        def both(s, all):  # what is not understood of one tool hides nothing of another
            s["properties"]["view"] = {"$ref": "#/elsewhere/View"}; all.pop("UpdateIssue")
        self.assertEqual(look("ListIssues", both), ["UpdateIssue"])


class Looks(unittest.TestCase):
    """When the list is looked at, by whom, and what a finding stops: tool A is altered, and B is not."""
    def setUp(self):
        self.kit, self.path = linear_agent_kit.use(self, fc_auth, fc_signin, fc_signlinear)
        self.good = [[], [{"name": "ListTeams", "inputSchema": {}}, {"name": "ListUsers", "inputSchema": {}}]]
        self.bad = [[], self.good[1][1:]]
        self.kit.tools = self.good
        self.kit.answers = {"ListTeams": {"teams": []}, "ListUsers": {"users": []}}
        for p in (mock.patch.dict(tools.EXPECTED, {"ListTeams": [{}], "ListUsers": [{}]}, clear=True), mock.patch.object(fc_linearwait, "TRANSIENT_WAITS", ())):
            p.start(); self.addCleanup(p.stop)

    def looks(self):
        return sum(method == "tools/list" and "cursor" not in sent["params"] for method, _, sent in self.kit.calls)

    def use(self, tool="ListUsers", holder="acme", seconds=60):
        return agent.Door(self.path, holder, time.monotonic() + seconds).read(tool, {})

    def file(self, holder="acme"):
        return self.path.with_name(f"linear-tools-{holder}.json")

    def ago(self, at=0, failed=None):
        """The last look was made `at` seconds ago, or failed so long ago."""
        tools.keep(self.path, "acme", **({"failed": time.time() - failed} if failed else {"at": time.time() - at, "failed": 0}))

    def test_the_first_use_of_a_day_looks_and_a_finding_stops_only_its_tool_until_a_look_finds_nothing(self):
        self.kit.tools = self.bad
        self.use(), self.use()
        self.assertEqual((self.looks(), stat.S_IMODE(self.file().stat().st_mode), tools.problem(self.path, "acme")), (1, 0o600, tools.CHANGED))
        self.assertNotIn("ListUsers", self.file().read_text())  # never the list
        with self.assertRaises(agent.Changed):
            self.use("ListTeams")
        self.assertNotIn("ListTeams", [tool for tool, _ in self.kit.ran])
        self.ago(601)  # a finding is looked at again after ten minutes, not the next day
        self.kit.refuse = {"tools/list": 500}
        with self.assertRaises(agent.Changed):  # a look that fails ends no finding
            self.use("ListTeams")
        self.kit.refuse, self.kit.tools = {}, self.good
        self.ago(601)
        self.assertEqual((self.use("ListTeams"), tools.problem(self.path, "acme"), self.looks()), ({"teams": []}, None, 3))
        self.ago(601); self.use()
        self.assertEqual(self.looks(), 3 if time.localtime(time.time() - 601)[:3] == time.localtime()[:3] else 4)  # nothing found: the next day

    def test_an_empty_list_is_a_failed_look_and_one_with_every_tool_renamed_is_a_finding(self):
        self.kit.tools = [[], []]
        self.use(); self.use()
        self.assertEqual((tools.problem(self.path, "acme"), tools.kept(self.path, "acme")["at"], self.looks()), (None, 0, 1))
        self.kit.tools = [[], [{**t, "name": "new_" + t["name"]} for t in self.good[1]]]
        self.ago(failed=601)
        self.use()
        with self.assertRaises(agent.Changed) as stopped:
            self.use()
        self.assertEqual({str(stopped.exception), tools.problem(self.path, "acme")},
                         {"Linear changed how its tools work, and this compose is older than that change. Update compose, or use a key meanwhile."})

    def test_the_doctor_waits_longer_for_a_slow_list_and_looks_after_one_that_failed_or_is_under_way(self):
        def slow(path, holder, seconds):
            time.sleep(min(seconds, 0.6))
            if seconds < 0.6:
                raise TimeoutError
            return self.bad[1]
        with mock.patch.object(fc_linearmcp, "tools", side_effect=slow) as listed, mock.patch.object(tools, "LOOK_SECONDS", 0.3):
            self.use()
            self.assertIsNone(tools.problem(self.path, "acme"))
            tools.daily(self.path, "acme", 5, anew=True)
            self.assertEqual((tools.problem(self.path, "acme"), listed.call_count), (tools.CHANGED, 2))
            self.file().unlink()
            command = threading.Thread(target=self.use)
            command.start()
            while listed.call_count < 3:
                time.sleep(0.01)
            tools.daily(self.path, "acme", 5, anew=True)
            command.join()
            self.assertEqual((tools.problem(self.path, "acme"), listed.call_count), (tools.CHANGED, 4))

    def test_an_updated_compose_starts_without_the_finding_and_an_older_one_keeps_it_for_a_week(self):
        self.kit.tools = self.bad
        self.use()
        for days, kept in ((6, tools.CHANGED), (8, None)):
            self.ago(days * 86400)
            with mock.patch.object(tools, "VERSION", f"newer{days}"):
                self.assertIsNone(tools.problem(self.path, "acme"))
                self.use()
            self.assertEqual(tools.problem(self.path, "acme"), kept)

    def test_a_look_that_fails_stops_nothing_says_nothing_and_is_tried_again_later(self):
        self.kit.refuse = {"tools/list": 500}
        with mock.patch("sys.stderr", io.StringIO()) as said, mock.patch.object(fc_linearwait, "TRANSIENT_WAITS", (0,)):
            self.assertEqual((self.use(), self.use(), self.looks(), said.getvalue()), ({"users": []}, {"users": []}, 1, ""))
        self.kit.refuse = {}
        self.ago(failed=601)
        self.use()
        self.assertEqual(self.looks(), 2)
        self.file().unlink()
        self.kit.always = 500
        with self.assertRaises(fc_linearwait.LinearNoAnswer):  # no Linear at all: no look, no file
            self.use()
        self.assertEqual((self.looks(), self.file().exists()), (2, False))

    def test_a_list_that_hangs_holds_an_answer_and_a_refusal_no_longer_than_the_look_may_take(self):
        self.kit.answers["ListTeams"] = "Unknown argument: x"
        hang = threading.Event(); self.addCleanup(hang.set)
        whole = self.kit.mcp
        def mcp(method, headers, sent):
            if method == "tools/list":
                self.kit.lock.release(); hang.wait(20); self.kit.lock.acquire()
            return whole(method, headers, sent)
        with mock.patch.object(self.kit, "mcp", mcp), mock.patch.object(tools, "LOOK_SECONDS", 0.5):
            for tool, asked in (("ListUsers", 1), ("ListTeams", 2)):  # the daily look, then the one after a refusal
                self.file().unlink(missing_ok=True)
                for _ in range(2):
                    began = time.monotonic()
                    try:
                        self.use(tool)
                    except agent.Refused:
                        pass
                    self.assertLess(time.monotonic() - began, 5)
                self.assertEqual((self.looks(), tools.kept(self.path, "acme")["failed"] > 0), (asked, True))

    def test_a_damaged_file_and_a_clock_that_went_back_are_looked_at_anew(self):
        for text in ("{", "[]", json.dumps({tools.VERSION: {"at": "x"}}), json.dumps({tools.VERSION: {"at": 1e300, "altered": [], "failed": 0}}),
                     json.dumps({tools.VERSION: {"at": time.time() + 3 * 86400, "altered": [], "failed": time.time() + 3 * 86400}})):
            with self.subTest(text):
                before = self.looks()
                self.file().write_text(text)
                self.use(), self.use()
                self.assertEqual(self.looks(), before + 1)

    def test_one_of_many_looks_and_the_others_do_not_wait(self):
        asked, go = threading.Event(), threading.Event()
        def listing(*_):
            asked.set(); go.wait(10)
            return self.good[1]
        with mock.patch.object(fc_linearmcp, "tools", side_effect=listing) as listed:
            first = threading.Thread(target=self.use)
            first.start()
            asked.wait(10)
            others = [self.use() for _ in range(3)]
            self.assertTrue(first.is_alive())
            go.set(); first.join(10)
        self.assertEqual((others, listed.call_count), ([{"users": []}] * 3, 1))

    def test_a_suspect_refusal_looks_once_and_is_told_as_it_is_when_the_tool_is_as_known(self):
        self.kit.answers["ListTeams"] = "Unknown argument: x"
        for _ in range(2):
            with self.assertRaises(agent.Refused):
                self.use("ListTeams")
        self.assertEqual(self.looks(), 1)
        self.kit.tools = self.bad
        self.ago(601)
        with self.assertRaises(agent.Changed):
            self.use("ListTeams")

    def test_two_sign_ins_have_a_finding_each_and_a_key_has_none(self):
        with fc_auth.change(self.path) as auth:
            auth["oauth"]["other"] = copy.deepcopy(auth["oauth"]["acme"])
            auth["workspaces"] = {"keyed": {"linear": "lin_api_x"}}
        self.kit.tools = self.bad
        self.use()
        self.kit.tools = self.good
        self.use(holder="other"); tools.daily(self.path, "keyed")
        self.assertEqual([tools.problem(self.path, w) for w in ("acme", "other", "keyed")], [tools.CHANGED, None, None])
        self.assertEqual((self.looks(), self.file("keyed").exists()), (2, False))

    def test_a_sign_in_forgets_what_the_last_one_found_and_leaves_the_look_to_the_next_command(self):
        tools.keep(self.path, "acme", at=time.time(), altered=["ListTeams"])
        with mock.patch.object(fc_signlinear, "_person", return_value=("Ann", "Acme", [])):
            fc_signlinear.connect(self.path, "acme")
        self.assertEqual((self.file().exists(), self.looks()), (False, 0))
        self.use()
        self.assertEqual(self.looks(), 1)
        fc_signlinear.disconnect(self.path, "acme")
        self.assertFalse(self.file().exists())

    def test_with_little_time_left_an_answer_does_not_wait_for_a_look(self):
        self.assertEqual((self.use(seconds=4), self.looks()), ({"users": []}, 0))


if __name__ == "__main__":
    unittest.main()
