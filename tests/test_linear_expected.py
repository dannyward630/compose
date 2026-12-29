import hermetic  # first: no test sees the real home
import ast, copy, os, sys, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_linearagent as agent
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


if __name__ == "__main__":
    unittest.main()
