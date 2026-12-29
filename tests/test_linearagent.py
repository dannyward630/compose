import hermetic  # first: no test sees the real home
import json, os, sys, time, unittest
from pathlib import Path
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")] + ["linear_world"]: sys.modules.pop(_m, None)
import fc_auth, fc_linearagent, fc_lineargql, fc_signin, fc_signlinear
import linear_world
from linear_world import uid


class Doors(unittest.TestCase):
    """Every question is asked through both doors of one made-up workspace, and the answers are the same."""
    def setUp(self):
        self.ask = linear_world.both(self, fc_auth, fc_signin, fc_signlinear, fc_linearagent)

    # ---------- group: teams, people, labels, files, the viewer ----------
    def test_who_is_signed_in(self):
        self.assertEqual(self.ask("{ viewer { id name organization { name } } }")["viewer"]["organization"], {"name": "Acme"})

    # ---------- group: reading tickets ----------
    def recorded(self, root):
        """Every question on record that asks for `root`, with the variables it declares."""
        texts = {json.loads(r["body"])["query"]: None for r in json.loads((Path(__file__).parent / "linear_agent" / "key-requests.json").read_text())}
        found = [t for t in texts if t.lstrip().startswith("query") and t[t.index("{") + 1:].lstrip().startswith(root + "(")]
        self.assertTrue(found)
        return found

    def test_every_question_about_one_issue(self):
        for text in self.recorded("issue"):
            for id in ("eng-2", uid(9, 3)):
                with self.subTest(text, id=id):
                    self.ask(text, {"id": id, "qa": "Skip QA", "after": None})

    FILTERS = [{"assignee": {"isMe": {"eq": True}}}, {"assignee": {"or": [{"name": {"eqIgnoreCase": "ann lee"}}, {"email": {"eqIgnoreCase": "x"}}]}}, {"searchableContent": {"contains": "card taken"}},
               {"parent": {"id": {"eq": "eng-2"}}}, *({"project": {"id": {"eq": uid(7, 1)}}, **more} for more in (
                   {"parent": {"id": {"eq": "ENG-1"}}, "state": {"or": [{"name": {"eqIgnoreCase": "todo"}}, {"name": {"eqIgnoreCase": "Canceled"}}]}}, {"description": {"contains": "```compose"}},
                   {"labels": {"some": {"or": [{"name": {"eqIgnoreCase": "ready"}}, {"name": {"eqIgnoreCase": "feature"}}]}}, "state": {"type": {"nin": ["completed"]}}},
                   {"labels": {"some": {"and": [{"name": {"eqIgnoreCase": "story"}}, {"parent": {"name": {"eqIgnoreCase": "type"}}}]}}, "assignee": {"isMe": {"eq": False}}}, {"searchableContent": {"contains": "receipt"}}))]

    def test_every_question_about_many_issues(self):
        ids = {"p": uid(7, 1), "project": uid(7, 1), "id": uid(9, 1), "ids": [uid(9, 1), "ENG-2", "ENG-99"], "qa": "Skip QA", "after": None}
        for text in self.recorded("issues"):
            for f in self.FILTERS if "$f:" in text else (None,):
                with self.subTest(text, f=f):
                    self.ask(text, {**ids, "f": f})

    def test_an_issue_that_is_not_there(self):
        with self.assertRaisesRegex(RuntimeError, "^Entity not found: Issue$"):
            self.ask("query($id: String!) { issue(id: $id) { id } }", {"id": "ENG-99"})

    def test_the_readiness_of_a_story_is_two_calls(self):
        import fc_readiness
        self.ask(fc_readiness.READINESS_TREE, {"id": "ENG-2"})
        self.assertEqual([tool for tool, _ in self.ask.kit.ran], ["RetrieveEntities", "ListDocuments"])

    def test_children_past_one_window_are_read_and_a_list_that_moved_is_read_again(self):
        linear_world.ISSUES += [linear_world._issue(n, f"Task {n}", 2, [4], 2) for n in range(10, 70)]
        question, moved = "query($id: String!) { issue(id: $id) { children(first: 100) { nodes { identifier } } } }", []
        retrieve = self.ask.kit.answers["RetrieveEntities"]
        def moving(a):
            if a["selectByType"]["Issue"]["subIssues"]["offset"] and not moved:
                moved.append(linear_world.ISSUES.pop(2))  # a child that was read is gone, so another slips past the second window
            return retrieve(a)
        self.assertEqual(len(self.ask(question, {"id": "ENG-2"})["issue"]["children"]["nodes"]), 62)
        self.ask.kit.answers["RetrieveEntities"] = moving
        got = fc_linearagent.answer(self.ask.path, "acme", question, {"id": "ENG-2"}, time.monotonic() + 60)
        self.assertEqual(len(got["issue"]["children"]["nodes"]), 61)

    def test_a_relation_whose_direction_is_not_plain_is_refused(self):
        row = {"id": "a", "relations": [{"id": "r", "type": "blocks", "issue": {"id": "b"}}]}
        with self.assertRaises(fc_linearagent.Changed):
            fc_linearagent.thing("Issue", row, None)["inverseRelations"]({})

    def test_which_ticket_a_comment_is_in_cannot_be_said(self):
        with self.assertRaisesRegex(RuntimeError, "delete the comment in Linear"):
            self.ask("query($id: String!) { comment(id: $id) { id issue { identifier } } }", {"id": uid(10, 1)})

    # ---------- group: writing tickets and relations ----------

    # ---------- group: comments, projects, milestones, documents ----------


if __name__ == "__main__":
    unittest.main()
