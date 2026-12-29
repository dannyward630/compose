import hermetic  # first: no test sees the real home
import json, os, sys, time, unittest
from pathlib import Path
from unittest import mock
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

    BOARD = "query($p: ID!) { issues(first: 100, filter: {project: {id: {eq: $p}}}) { nodes { identifier description labels { nodes { name } } } } }"
    BLOCKED = "query($p: ID!) { issues(filter: {project: {id: {eq: $p}}}) { nodes { identifier inverseRelations { nodes { issue { identifier state { name } } } } } } }"

    LABELLED = BOARD.replace(" description", "")

    def many(self):
        """Sixty tasks changed after the first seven tickets, so that those are on the second page of what changed."""
        linear_world.ISSUES += [{**linear_world._issue(n, f"Task {n}", 2, [4], 2), "updatedAt": "2026-12-27T08:00:00.000Z"} for n in range(10, 70)]

    def board(self, question=BOARD):
        """The tools that one read of the project's issues used."""
        self.ask.kit.ran.clear()
        self.ask(question, {"p": uid(7, 1)})
        return [tool for tool, _ in self.ask.kit.ran]

    def test_a_projects_issues_are_kept_and_only_what_changed_is_read_again(self):
        store = self.ask.path.parent / "linear-issues"
        self.assertEqual(self.board(), ["ListIssues", "RetrieveEntities"])
        self.assertEqual(self.board(), ["ListIssues"])
        self.assertEqual({p.stat().st_mode & 0o777 for p in (store, *store.iterdir())}, {0o700, 0o600})
        linear_world.ISSUES[4].update(description="New", updatedAt="2026-12-28T08:00:00.000Z")
        self.assertEqual(self.board(), ["ListIssues", "RetrieveEntities"])
        linear_world.ISSUES[3]["blockedBy"].clear()  # no updatedAt tells of it
        self.assertEqual(self.board(self.BLOCKED), ["ListIssues", "RetrieveEntities"])

    def test_a_list_somebody_looks_at_has_no_ticket_that_left(self):
        self.board()
        linear_world.ISSUES.pop(4)
        for question, more in ((self.LABELLED, {}), (self.BOARD, {"description": {"contains": "```compose"}})):  # `linear list`, and next-task-id
            with self.subTest(more):
                self.ask(question.replace("($p: ID!)", "($f: IssueFilter)").replace("{project: {id: {eq: $p}}}", "$f"), {"f": {"project": {"id": {"eq": uid(7, 1)}}, **more}})

    def test_what_ground_reads_is_kept_and_a_ticket_that_is_gone_is_looked_for_once(self):
        import fc_groundsrc
        self.board(fc_groundsrc.ISSUES_QUERY)
        self.assertEqual(self.board(fc_groundsrc.ISSUES_QUERY), ["ListIssues"])
        linear_world.ISSUES.pop(4)
        self.assertGreater(len(self.board(self.BLOCKED)), 3)
        self.assertEqual(self.board(self.BLOCKED), ["ListIssues", "RetrieveEntities"])

    def test_lists_come_newest_first(self):
        for n, i in enumerate(linear_world.ISSUES):
            i["createdAt"] = f"2026-12-0{1 + n * 3 % 7}T08:00:00.000Z"
        first = lambda found: [i["identifier"] for i in found]
        for question, f in ((self.LABELLED, "{project: {id: {eq: $p}}}"), (self.BOARD, "{project: {id: {eq: $p}}}"), (self.LABELLED, "{parent: {id: {eq: $p}}}")):
            with self.subTest(question, f=f):
                text, given = question.replace("{project: {id: {eq: $p}}}", f), {"p": uid(9, 1) if "parent" in f else uid(7, 1)}
                self.assertEqual(first(self.ask(text, given)["issues"]["nodes"]), first(linear_world.key(text, given)["issues"]["nodes"]))

    def test_only_the_text_of_a_ticket_asked_for_itself_counts_for_an_edit(self):
        fc_linearagent._given.clear()
        self.ask("query($id: String!) { issue(id: $id) { description parent { description } children { nodes { description } } } }", {"id": "ENG-2"})
        self.board(self.BOARD.replace(" description", "").replace("identifier", "identifier parent { description }"))
        self.assertEqual(list(fc_linearagent._given), [("Issue", uid(9, 2))])
        self.board()
        self.assertEqual(len(fc_linearagent._given), 6)

    def test_a_ticket_that_slips_between_two_pages_is_found(self):
        self.many()
        listed, gone = self.ask.kit.answers["ListIssues"], []
        def moving(a):
            if a.get("skip") and not gone:
                gone.append(linear_world.ISSUES.pop(2))
            return listed(a)
        self.ask.kit.answers["ListIssues"] = moving
        got = fc_linearagent.answer(self.ask.path, "acme", "query($p: ID!) { issues(first: 100, filter: {project: {id: {eq: $p}}}) { nodes { identifier } } }", {"p": uid(7, 1)}, time.monotonic() + 60)
        self.assertEqual(len(got["issues"]["nodes"]), 65)

    def test_an_issue_that_is_not_there(self):
        with self.assertRaisesRegex(RuntimeError, "^Entity not found: Issue$"):
            self.ask("query($id: String!) { issue(id: $id) { id } }", {"id": "ENG-99"})

    def test_the_readiness_of_a_story_is_three_calls(self):
        import fc_readiness
        self.ask(fc_readiness.READINESS_TREE, {"id": "ENG-2"})
        self.assertEqual([tool for tool, _ in self.ask.kit.ran], ["RetrieveEntities", "ListDocuments", "RetrieveEntities"])

    def test_children_past_one_window_are_read_and_a_list_that_moved_is_read_again(self):
        self.many()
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

    def test_a_blocker_whose_direction_is_not_plain_is_refused_and_another_kind_left_out(self):
        blockers = lambda word: fc_linearagent.thing("Issue", {"id": "a", "relations": [{"type": word, "issue": {"id": "b"}}]}, None)["inverseRelations"]({})
        self.assertEqual((len(blockers("blocked by")), blockers("similar to")), (1, []))
        with self.assertRaises(fc_linearagent.Changed):
            blockers("blocks")

    def test_what_does_not_say_that_it_is_whole_is_refused(self):
        retrieve, listed = self.ask.kit.answers["RetrieveEntities"], self.ask.kit.answers["ListIssues"]
        def children(change):
            def answer(a):
                out = retrieve(a)
                out["entities"][0]["subIssues"] = change(out["entities"][0]["subIssues"])
                return out
            return {"RetrieveEntities": answer}, "query { issue(id: \"ENG-2\") { children { nodes { identifier } } } }"
        def time_of(a):
            out = listed(a)
            out["items"][0]["updatedAt"] = "2026-12-29"
            return out
        for what, (answers, question) in {"a plain list": children(lambda v: v["items"]), "no count": children(lambda v: {**v, "page": {"hasMore": False}}),
                                          "a day in place of a time": ({"ListIssues": time_of}, self.BOARD)}.items():
            with self.subTest(what), mock.patch.dict(self.ask.kit.answers, answers), self.assertRaises(fc_linearagent.Changed):
                fc_linearagent.answer(self.ask.path, "acme", question, {"p": uid(7, 1)}, time.monotonic() + 60)

    def test_which_ticket_a_comment_is_in_cannot_be_said(self):
        with self.assertRaisesRegex(RuntimeError, "delete the comment in Linear"):
            self.ask("query($id: String!) { comment(id: $id) { id issue { identifier } } }", {"id": uid(10, 1)})

    # ---------- group: writing tickets and relations ----------

    # ---------- group: comments, projects, milestones, documents ----------


if __name__ == "__main__":
    unittest.main()
