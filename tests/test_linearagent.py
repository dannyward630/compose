import hermetic  # first: no test sees the real home
import os, sys, threading, time, unittest
from unittest import mock
from pathlib import Path
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")] + ["linear_world"]: sys.modules.pop(_m, None)
import fc_auth, fc_change, fc_linear, fc_linearagent, fc_lineargql, fc_signin, fc_signlinear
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

    # ---------- group: writing tickets and relations ----------
    def gave(self, n, text=None, labels=None):
        """Ticket n was read in this process, as it is now unless a text or labels are given."""
        ticket = linear_world.ISSUES[n - 1]
        fc_linearagent.gave("Issue", ticket["id"], ticket["description"] if text is None else text)
        fc_linearagent._memory()["labels", ticket["id"]] = ticket["labels"] if labels is None else labels

    def test_a_text_is_replaced_only_when_it_is_the_one_this_thread_last_read(self):
        fc_linearagent._memory().clear()
        door = fc_linearagent.Door(self.ask.path, "acme", time.monotonic() + 60)
        check = lambda: fc_linearagent.check(door, "Issue", "ENG-2")
        with self.assertRaisesRegex(RuntimeError, "Read the ticket first"):
            check()
        self.gave(2)
        self.assertEqual(check(), uid(9, 2))
        with self.assertRaisesRegex(RuntimeError, "Read the ticket first"):  # one reading is good for one edit
            check()
        self.gave(2, "as it was")
        other = threading.Thread(target=self.gave, args=(2,))
        other.start(); other.join()
        with self.assertRaisesRegex(RuntimeError, "changed meanwhile, so nothing was written"):
            check()

    def update(self, id, **given):
        return self.ask("mutation($id: String!, $in: IssueUpdateInput!) { issueUpdate(id: $id, input: $in) { success } }", {"id": id, "in": given})

    def sent(self, tool="UpdateIssue"):
        return [a for name, a in self.ask.kit.ran if name == tool]

    def test_a_ticket_takes_each_field_and_null_clears_one(self):
        self.update(uid(9, 1), title="Paying", priority=1, stateId=uid(3, 4), assigneeId=uid(1, 2), projectMilestoneId=None, parentId=uid(9, 6), projectId=uid(7, 1))
        self.assertEqual([name for name, _ in self.ask.kit.ran], ["UpdateIssue"])  # one call when the ticket comes by its UUID
        self.update("ENG-3", assigneeId=None, parentId=None, projectId=None)
        self.assertEqual(self.sent()[1], {"issue": {"id": uid(9, 3)}, "assignee": None, "parent": None, "project": None})

    def test_what_a_ticket_does_not_take_is_refused_before_anything_is_sent(self):
        for given in ({"title": "x", "estimate": 3}, {"stateId": None}, {"labelIds": [], "addedLabelIds": []}, {"removedLabelIds": None}):
            with self.subTest(given), self.assertRaises(fc_lineargql.Unknown):
                self.update(uid(9, 1), **given)
        with self.assertRaises(fc_lineargql.Unknown):
            self.ask("mutation($id: String!) { issueUpdate(id: $id, input: {title: x}) { issue { url } } }", {"id": uid(9, 1)})
        self.assertEqual(self.ask.kit.ran, [])

    def test_a_text_goes_out_whole_and_not_over_one_that_changed(self):
        self.gave(2)
        self.update("ENG-2", description="New\n")
        self.assertEqual(self.sent()[0]["description"], [{"type": "replace", "value": "New\n"}])
        self.gave(2, "as it was")
        with self.assertRaisesRegex(RuntimeError, "The ticket changed meanwhile, so nothing was written. Read it again and repeat the edit."):
            self.update("ENG-2", description="Newer")
        self.assertEqual(len(self.sent()), 1)

    def test_a_whole_list_of_labels_spares_one_compose_never_saw(self):
        ready, story, other = uid(4, 5), uid(4, 3), uid(4, 9)
        self.gave(2)
        self.update(uid(9, 2), labelIds=[story])
        self.assertEqual(self.sent()[0]["labels"], [{"type": "remove", "ids": [ready]}])
        self.update(uid(9, 2), labelIds=[story, ready])  # counts from what the write before left
        linear_world.LABELS.append({"id": other, "name": "Asked by Ann", "isGroup": False, "groupType": None, "parent": None})
        linear_world.ISSUES[1]["labels"].append(other)
        fc_linearagent.answer(self.ask.path, "acme", "mutation($id: String!, $l: [String!]!) { issueUpdate(id: $id, input: {labelIds: $l}) { success } }",
                              {"id": uid(9, 2), "l": [story]}, time.monotonic() + 60)
        self.assertEqual(linear_world.ISSUES[1]["labels"], [story, other])

    def test_labels_are_what_an_answer_gave_out_not_what_it_left_out(self):
        fc_linearagent._labels_given({"issues": {"nodes": [{"id": uid(9, 2), "labels": {"nodes": [{"id": uid(4, 3)}]}}]}})
        self.assertEqual(fc_linearagent._memory()["labels", uid(9, 2)], [uid(4, 3)])

    def test_a_label_changes_its_group_only_when_the_old_one_goes_with_it(self):
        task, story = uid(4, 4), uid(4, 3)
        with self.assertRaisesRegex(RuntimeError, "has the label Story, and it takes only one of that group, so nothing was written"):
            self.update(uid(9, 2), addedLabelIds=[task])
        self.assertEqual(self.sent(), [])
        self.update(uid(9, 2), removedLabelIds=[story], addedLabelIds=[task])
        self.assertEqual(self.sent()[0]["labels"], [{"type": "remove", "ids": [story]}, {"type": "add", "ids": [task]}])

    def test_an_undo_replaces_only_the_text_its_change_was_checked_against(self):
        now = linear_world.ISSUES[1]["description"]
        write = lambda query, variables: fc_linearagent.answer(self.ask.path, "acme", query, variables, time.monotonic() + 60)
        def read(ident):
            self.gave(2)
            return {"id": uid(9, 2), "description": now}
        with mock.patch.object(fc_linear, "linear_issue", read), mock.patch.object(fc_linear, "linear_gql", write):
            with self.assertRaisesRegex(RuntimeError, "changed meanwhile"):
                fc_change.linear_restore("ENG-2", {"description": "Before"}, "What the last sync read")
            fc_change.linear_restore("ENG-2", {"description": "Before"}, now.replace("- [ ]", "* [ ]"))
        self.assertEqual(linear_world.ISSUES[1]["description"], "Before")

    CREATE = "mutation($in: IssueCreateInput!) { issueCreate(input: $in) { issue { id identifier } } }"
    NEW = {"teamId": uid(5, 1), "projectId": uid(7, 1), "title": "Refunds", "description": "Why\n", "stateId": uid(3, 2), "labelIds": [uid(4, 3), uid(4, 5)], "priority": 1,
           "projectMilestoneId": uid(6, 1), "assigneeId": uid(1, 2), "parentId": uid(9, 1)}

    def test_a_ticket_is_made_with_every_field_and_null_leaves_one_out(self):
        self.assertEqual(self.ask(self.CREATE, {"in": self.NEW})["issueCreate"]["issue"], {"id": uid(9, 8), "identifier": "ENG-8"})
        linear_world.ISSUES.pop()
        self.ask(self.CREATE, {"in": {**self.NEW, "assigneeId": None, "projectMilestoneId": None}})
        for given in ({"title": "x"}, {**self.NEW, "estimate": None}):
            with self.assertRaises(fc_lineargql.Unknown):
                self.ask(self.CREATE, {"in": given})
        self.assertEqual(len(self.sent("CreateIssue")), 2)

    def test_a_new_ticket_whose_answer_is_lost_or_names_none_may_exist_and_is_not_made_twice(self):
        for fault, answer in (("cut", linear_world.TOOLS["CreateIssue"]), (None, {"done": True})):
            self.ask.kit.faults, self.ask.kit.answers["CreateIssue"] = [fault], answer
            with self.assertRaises(OSError):  # what `linear create` takes for "it may have been created"
                self.ask(self.CREATE, {"in": self.NEW})
        self.assertEqual(len(self.sent("CreateIssue")), 2)

    def test_a_comment_is_posted_and_deleted(self):
        self.ask("mutation($id: String!, $b: String!) { commentCreate(input: {issueId: $id, body: $b}) { success } }", {"id": uid(9, 3), "b": "Done"})
        self.ask("mutation($id: String!) { commentDelete(id: $id) { success } }", {"id": uid(10, 1)})
        self.assertEqual([c["body"] for c in linear_world.COMMENTS], ["Done"])

    def unblock(self, by, blocked):
        return self.ask("mutation($id: String!) { issueRelationDelete(id: $id) { success } }", {"id": fc_linearagent.relation_id("blocks", uid(9, by), uid(9, blocked))})

    def test_a_relation_is_made_in_its_direction(self):
        for type in ("blocks", "duplicate"):
            self.ask("mutation($a: String!, $b: String!) { issueRelationCreate(input: {issueId: $a, relatedIssueId: $b, type: %s}) { success } }" % type, {"a": uid(9, 6), "b": uid(9, 5)})
        self.assertEqual([a["issueRelations"] for a in self.sent()], [[{"isBlocking": uid(9, 5)}], [{"isDuplicateOf": uid(9, 5)}]])

    def test_only_the_relation_named_is_gone_after_a_removal(self):
        self.unblock(3, 4)
        self.assertEqual(len(self.sent()), 1)
        linear_world.OTHERS.append(("related", uid(9, 2), uid(9, 5)))
        self.unblock(2, 5)  # through both doors, so the other relation has to be there after
        with self.assertRaisesRegex(RuntimeError, "^Entity not found: IssueRelation$"):
            self.unblock(2, 5)
        self.assertEqual(len(self.sent()), 3)

    def test_a_removal_that_would_cost_another_relation_is_refused(self):
        linear_world.OTHERS.append(("duplicate", uid(9, 2), uid(9, 5)))
        with self.assertRaisesRegex(RuntimeError, "ENG-2 and ENG-5 have another relation too.*nothing was changed"):
            self.unblock(2, 5)
        self.assertEqual(self.sent(), [])

    def test_a_removal_that_stops_half_way_names_what_may_be_missing(self):
        linear_world.OTHERS.append(("related", uid(9, 5), uid(9, 2)))
        blocked, before = linear_world.ISSUES[4], list(linear_world.OTHERS)
        for faults, error in (([None, "cut"], ConnectionError), ([None, None, "cut"], ConnectionError), ([None, None, 400], RuntimeError)):
            with self.subTest(faults):
                blocked["blockedBy"], linear_world.OTHERS[:], self.ask.kit.faults = [uid(9, 2)], before, list(faults)
                with self.assertRaisesRegex(error, "add it if .*: ENG-2 is related to ENG-5"):
                    self.unblock(2, 5)

    # ---------- group: comments, projects, milestones, documents ----------


if __name__ == "__main__":
    unittest.main()
