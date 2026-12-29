import hermetic  # first: no test sees the real home
import json, os, re, sys, unittest
from pathlib import Path
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")] + ["linear_world"]: sys.modules.pop(_m, None)
import fc_linearagent as agent, fc_lineardoor, fc_linearmcp
import linear_world
from linear_world import uid

CALLS = json.loads((Path(__file__).parent / "linear_agent" / "shapes-2026-12-29.json").read_text())["calls"]
IDS = {"Issue": [uid(9, 2), uid(9, 3), uid(9, 4)], "Project": [uid(7, 1)], "Document": [uid(8, 1)], "Team": [uid(5, 1)]}
UNUSED = ("DescribeEntityTypes", "ReadSkillGuide", "SearchEntities", "QueryIssueActivity", "NoSuchTool")  # compose calls none of these


def differs(shape, real, at="answer"):
    """Where `real`, an answer of the stand-in, is not of the `shape` a real one had, else None. What is null or empty on one side proves nothing."""
    if shape is None or real is None:
        return None
    if isinstance(shape, dict) and "<list>" in shape:
        if not isinstance(real, list):
            return f"{at}: no list"
        return next((why for x in real for why in [differs(shape["items"][0], x, at + "[]")] if why), None) if shape["items"] else None
    if isinstance(shape, dict):
        if not isinstance(real, dict) or "<keys>" not in shape and set(shape) != set(real):
            return f"{at}: {sorted(set(shape) ^ set(real) if isinstance(real, dict) else shape)}"
        return next((why for k in shape if k in real for why in [differs(shape[k], real[k], f"{at}.{k}")] if why), None)
    if not isinstance(shape, str):
        return None if type(shape) is type(real) else f"{at}: {real!r} for {shape!r}"
    if not isinstance(real, str):
        return f"{at}: {real!r} for {shape!r}"
    if shape.startswith("9999-"):
        return None if re.sub(r"\d", "9", real) == shape else f"{at}: {real!r} for {shape!r}"
    kind = {"<uuid>": r"[0-9a-f-]{36}", "<identifier>": r"[A-Z]+-\d+"}.get(shape) or (r"https://" + re.escape(shape).replace(r"\*", r"[^/\s]+").replace("<identifier>", r"[A-Z]+-\d+") if shape.startswith("linear.app") else r"(?s).*")
    return None if re.fullmatch(kind, real) else f"{at}: {real!r} for {shape!r}"


class StandIn(unittest.TestCase):
    """The stand-in answers in the forms of the real server, and compose asks for no field the real server refused."""
    def test_it_answers_as_the_real_server_did(self):
        compared = 0
        for n, call in enumerate(CALLS):
            sent, selected = call["arguments"], call["arguments"].get("select") or call["arguments"].get("selectByType")
            if call["answered"] != "structuredContent" or call["tool"] in UNUSED or "filter" in sent or not selected or "state" in str(selected) and "issueStates" not in str(selected):
                continue  # not used by compose, or with nothing selected, or `state`, another name for `status`
            kind = sent["entities"][0]["type"] if "entities" in sent else None
            for id in IDS.get(kind, [None]):
                a = json.loads(json.dumps(sent).replace("<uuid>", id or (IDS["Project"][0] if "Project" in str(sent) else IDS["Team"][0])).replace("<identifier>", "ENG-2"))
                for e in a.get("entities", ()):
                    e["id"] = id
                a = json.loads(json.dumps(a).replace('"content": true', '"body": true')) if kind == "Document" or call["tool"] == "ListDocuments" else a
                with self.subTest(n=n, what=call["what"], id=id):
                    got = linear_world.TOOLS[call["tool"]]({"limit": 50, "orderBy": "updatedAt", **a})
                    self.assertIsInstance(got, dict, got)
                    self.assertIsNone(differs(call["shape"], got))
                    compared += 1
        self.assertGreater(compared, 60)

    def test_a_thing_that_is_not_there_is_left_out_and_an_unknown_field_is_refused_in_linears_words(self):
        retrieve = linear_world.TOOLS["RetrieveEntities"]
        gone = next(c for c in CALLS if c["what"] == "an id that does not exist")
        self.assertIsNone(differs(gone["shape"], retrieve({"entities": [{"type": "Issue", "id": uid(9, 99)}], "selectByType": {"Issue": {"id": True}}})))
        words = [r for c in CALLS for r in c.get("refusal") or ()]
        said = retrieve({"entities": [{"type": "Issue", "id": uid(9, 2)}], "selectByType": {"Issue": {"relations": {"select": {"type": True}}}}})
        self.assertIn(said, words)
        for text in words:
            if "has no field" in text or "Unsupported filter field" in text:
                refused = fc_linearmcp._refusal("ListIssues", text)
                self.assertEqual((refused.suspect, fc_lineardoor.missing(refused)), (True, False), text)
        self.assertTrue(fc_linearmcp._refusal("NoSuchTool", "Tool NoSuchTool not found", -32602).suspect)

    def test_compose_asks_for_fields_the_real_server_has(self):
        """The stand-in refuses any other in every test that asks through the door; here is each field of each kind compose knows, and what is not proven yet."""
        inside = {"Issue": {"labels": "IssueLabel", "comments": "Comment", "attachments": "Attachment", "projectMilestone": "ProjectMilestone", "assignee": "User", "relations": "Issue.relations"}}
        asked = {kind: {name for name, how, _ in fields.values() if name} for kind, fields in fc_lineardoor.FIELDS.items()}
        issue = {name: how["select"] for name, how, _ in fc_lineardoor.FIELDS["Issue"].values() if name and isinstance(how, dict) and "select" in how}
        for name, kind in inside["Issue"].items():
            asked.setdefault(kind, set()).update(issue.get(name, ()))
        asked["IssueLabel"] |= set(agent.fc_linearteams.LABEL)
        asked["Issue.relations"] |= set(agent.fc_linearedits.RELATED)
        known = lambda kind: linear_world.LISTS.get(kind, set()) | linear_world.PROVED.get(kind, set())
        self.assertEqual({kind: names - known(kind) for kind, names in asked.items() if names - known(kind)}, linear_world.GUESSED)
        self.assertEqual({kind for kind in asked if kind not in linear_world.LISTS}, {"Team", "WorkflowState", "User", "Comment", "Attachment", "ProjectMilestone"})  # no refusal listed the fields of these


if __name__ == "__main__":
    unittest.main()
