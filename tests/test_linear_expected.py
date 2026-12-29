import hermetic  # first: no test sees the real home
import ast, copy, json, os, stat, sys, threading, time, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_auth, fc_linearagent as agent, fc_linearmcp, fc_linearwait, fc_signin, fc_signlinear
import fc_linearapi  # noqa: F401  it gives fc_signlinear the look
import linear_agent_kit
from linear_agent_kit import TOOLS


class Expected(unittest.TestCase):
    """What compose sends to Linear's tools, against the list the real server gave."""
    def test_every_entry_is_as_the_real_list_has_it(self):
        self.assertEqual(agent.altered(list(TOOLS.values())), [])

    def test_every_tool_the_module_names_has_an_entry(self):
        tree = ast.parse(Path(agent.__file__).read_text())
        said = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)} & set(TOOLS)
        said |= {n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("read", "write", "pages")
                 and n.args and isinstance(n.args[0], ast.Constant)}
        self.assertEqual(said - set(agent.EXPECTED), set())

    def test_what_counts_as_altered_and_what_does_not(self):
        project = {"view": {"type": "Project", "projectId": True}}
        sent = {"ListIssues": ["limit", "select", project, {"view": {"type": "Team", "teamId": True, "facet": "all"}}],
                "UpdateIssue": ["issue", "labels.type", "labels.ids"], "RetrieveEntities": [{"entities": [{"type": "Issue", "id": True}]}, "selectByType.Issue"]}
        def look(tool, change):
            tools = copy.deepcopy({n: TOOLS[n] for n in sent})
            change(tools[tool]["inputSchema"], tools)
            with mock.patch.dict(agent.EXPECTED, sent, clear=True):
                return agent.altered(list(tools.values())[::-1])
        def form(schema, kind):
            return next(f for f in schema["properties"]["view"]["oneOf"] if f["properties"]["type"].get("const") == kind)
        labels = lambda s: s["properties"]["labels"]["items"]["anyOf"][0]
        kinds = lambda s: s["properties"]["entities"]["items"]["properties"]["type"]["enum"]
        for what, tool, change in (
                ("a tool", "ListIssues", lambda s, all: all.pop("ListIssues")),
                ("an input", "ListIssues", lambda s, _: s["properties"].pop("limit")),
                ("a form of an input", "ListIssues", lambda s, _: form(s, "Project")["properties"].pop("projectId")),
                ("a constant", "ListIssues", lambda s, _: form(s, "Project")["properties"]["type"].update(const="Projects")),
                ("a value", "ListIssues", lambda s, _: form(s, "Team")["properties"]["facet"]["enum"].remove("all")),
                ("a nested input of a list, by dots", "UpdateIssue", lambda s, _: labels(s)["properties"].pop("ids")),
                ("a value in a list", "RetrieveEntities", lambda s, _: kinds(s).remove("Issue")),
                ("a name that is a value", "RetrieveEntities", lambda s, _: s["properties"]["selectByType"]["propertyNames"]["enum"].remove("Issue")),
                ("an input forbidden by its schema", "ListIssues", lambda s, _: s["properties"].update(limit={"not": {}})),
                ("an input behind a reference", "ListIssues", lambda s, _: s["$defs"].update(View=s["properties"]["view"]) or s["properties"].update(view={"$ref": "#/$defs/View"}) or form({"properties": {"view": s["$defs"]["View"]}}, "Project")["properties"].pop("projectId")),
                ("a new required input", "ListIssues", lambda s, _: s.update(required=["view", "why"])),
                ("a required input only another form sends", "ListIssues", lambda s, _: form(s, "Project").update(required=["type", "projectId", "facet"])),
                ("a new required nested input, by dots", "UpdateIssue", lambda s, _: labels(s).update(required=["type", "ids", "why"]))):
            with self.subTest(what):
                self.assertEqual(look(tool, change), [tool])
        for what, change in (("nothing", lambda s, _: None), ("words, an optional input, a new tool", lambda s, all: (s.update(description="x"), s["properties"].update(more={"type": "string"}), all.update(New={"name": "New", "inputSchema": {}}))),
                             ("an input moved behind a reference", lambda s, _: s["$defs"].update(View=s["properties"]["view"]) or s["properties"].update(view={"$ref": "#/$defs/View"})),
                             ("another form", lambda s, _: s["properties"]["view"]["oneOf"].reverse()), ("required what compose sends", lambda s, _: s.update(required=["view", "limit"]))):
            with self.subTest(what):
                self.assertEqual(look("ListIssues", change), [])


class Looks(unittest.TestCase):
    """When the list is looked at, by whom, and what a finding stops: tool A is altered, and B is not."""
    def setUp(self):
        self.kit, self.path = linear_agent_kit.use(self, fc_auth, fc_signin, fc_signlinear)
        self.good = [[], [{"name": "ListTeams", "inputSchema": {}}, {"name": "ListUsers", "inputSchema": {}}]]
        self.bad = [[], self.good[1][1:]]
        self.kit.tools = self.good
        self.kit.answers = {"ListTeams": {"teams": []}, "ListUsers": {"users": []}}
        for p in (mock.patch.dict(agent.EXPECTED, {"ListTeams": [], "ListUsers": []}, clear=True), mock.patch.object(fc_linearwait, "TRANSIENT_WAITS", ()), mock.patch("sys.stderr")):
            p.start(); self.addCleanup(p.stop)

    def looks(self):
        return sum(method == "tools/list" and "cursor" not in sent["params"] for method, _, sent in self.kit.calls)

    def use(self, tool="ListUsers", holder="acme", seconds=60):
        return agent.Door(self.path, holder, time.monotonic() + seconds).read(tool, {})

    def file(self, holder="acme"):
        return self.path.with_name(f"linear-tools-{holder}.json")

    def yesterday(self):
        agent._keep(self.path, "acme", at=time.time() - 86400)

    def test_the_first_use_of_a_day_looks_and_a_finding_stops_only_its_tool_until_a_look_finds_nothing(self):
        self.kit.tools = self.bad
        self.use(), self.use()
        self.assertEqual((self.looks(), stat.S_IMODE(self.file().stat().st_mode), agent.problem(self.path, "acme")), (1, 0o600, agent.CHANGED))
        self.assertNotIn("ListUsers", self.file().read_text())  # never the list
        with self.assertRaises(agent.Changed):
            self.use("ListTeams")
        self.assertNotIn("ListTeams", [tool for tool, _ in self.kit.ran])
        self.yesterday()
        self.kit.refuse = {"tools/list": 500}
        with self.assertRaises(agent.Changed):  # a look that fails ends no finding
            self.use("ListTeams")
        self.kit.refuse, self.kit.tools = {}, self.good
        self.yesterday(); agent._keep(self.path, "acme", failed=0)
        self.assertEqual(self.use("ListTeams"), {"teams": []})
        self.assertIsNone(agent.problem(self.path, "acme"))

    def test_an_updated_compose_starts_without_the_finding_and_an_older_one_keeps_it(self):
        self.kit.tools = self.bad
        self.use()
        with mock.patch.object(agent, "MINE", "newer"):
            self.assertIsNone(agent.problem(self.path, "acme"))
            self.use()
        self.assertEqual((agent.problem(self.path, "acme"), self.looks()), (agent.CHANGED, 2))

    def test_a_look_that_fails_stops_nothing_and_is_tried_again_later(self):
        self.kit.refuse = {"tools/list": 500}
        self.assertEqual((self.use(), self.use(), self.looks()), ({"users": []}, {"users": []}, 1))
        self.kit.refuse = {}
        with mock.patch.object(agent, "AGAIN", 0):
            self.use()
        self.assertEqual(self.looks(), 2)
        self.file().unlink()
        self.kit.always = 500
        with self.assertRaises(fc_linearwait.LinearNoAnswer):  # no Linear at all: no look, no file
            self.use()
        self.assertEqual((self.looks(), self.file().exists()), (2, False))

    def test_a_damaged_file_and_a_clock_that_went_back_are_looked_at_anew(self):
        for text in ("{", "[]", json.dumps({agent.MINE: {"at": "x"}}), json.dumps({agent.MINE: {"at": 1e300, "altered": [], "failed": 0}}),
                     json.dumps({agent.MINE: {"at": time.time() + 3 * 86400, "altered": [], "failed": time.time() + 3 * 86400}})):
            with self.subTest(text):
                before = self.looks()
                self.file().write_text(text)
                self.use(), self.use()
                self.assertEqual(self.looks(), before + 1)

    def test_one_of_many_looks_and_the_others_do_not_wait(self):
        asked, go = threading.Event(), threading.Event()
        def tools(*_):
            asked.set(); go.wait(10)
            return self.good[1]
        with mock.patch.object(fc_linearmcp, "tools", side_effect=tools) as listed:
            first = threading.Thread(target=self.use)
            first.start()
            asked.wait(10)
            others = [self.use() for _ in range(3)]
            self.assertTrue(first.is_alive())
            go.set(); first.join(10)
        self.assertEqual((others, listed.call_count), ([{"users": []}] * 3, 1))

    def test_a_suspect_refusal_looks_once_and_is_told_as_it_is_when_the_tool_is_as_known(self):
        self.use()
        self.kit.answers["ListTeams"] = "Unknown argument: x"
        agent._keep(self.path, "acme", at=time.time() - 120)
        for _ in range(2):
            with self.assertRaises(agent.Refused):
                self.use("ListTeams")
        self.assertEqual(self.looks(), 2)
        self.kit.tools = self.bad
        agent._keep(self.path, "acme", at=time.time() - 120)
        with self.assertRaises(agent.Changed):
            self.use("ListTeams")

    def test_two_sign_ins_have_a_finding_each_and_a_key_has_none(self):
        with fc_auth.change(self.path) as auth:
            auth["oauth"]["other"] = copy.deepcopy(auth["oauth"]["acme"])
            auth["workspaces"] = {"keyed": {"linear": "lin_api_x"}}
        self.kit.tools = self.bad
        self.use()
        self.kit.tools = self.good
        self.use(holder="other"); agent.daily(self.path, "keyed")
        self.assertEqual([agent.problem(self.path, w) for w in ("acme", "other", "keyed")], [agent.CHANGED, None, None])
        self.assertEqual((self.looks(), self.file("keyed").exists()), (2, False))

    def test_a_new_sign_in_is_looked_at_and_forgets_what_the_last_one_found(self):
        self.kit.tools = self.bad
        fc_signlinear.signed_in(self.path, "acme")  # as fc_linearapi put it there
        self.assertEqual(agent.problem(self.path, "acme"), agent.CHANGED)
        self.kit.refuse = {"tools/list": 500}
        agent.signed_in(self.path, "acme")
        self.assertFalse(self.file().exists())

    def test_with_little_time_left_an_answer_does_not_wait_for_a_look(self):
        self.assertEqual((self.use(seconds=10), self.looks()), ({"users": []}, 0))


if __name__ == "__main__":
    unittest.main()
