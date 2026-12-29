import hermetic  # first: no test sees the real home
import contextlib, io, json, os, sys, tempfile, threading, time, unittest
from types import SimpleNamespace
from unittest import mock
from pathlib import Path
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")] + ["linear_world"]: sys.modules.pop(_m, None)
import fc_auth, fc_change, fc_config, fc_core, fc_decide, fc_evidence, fc_linear, fc_linear_cmd, fc_linearagent, fc_lineargql, fc_linearwait, fc_pace, fc_policy, fc_quick, fc_readiness, fc_regress, fc_repolist, fc_route
import fc_linearmcp, fc_signin, fc_signlinear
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

    def refused(self, why, n=2, new="New"):
        before, sent = linear_world.ISSUES[n - 1]["description"], len(self.sent())
        with self.assertRaisesRegex(RuntimeError, why):
            self.update(uid(9, n), description=new)
        self.assertEqual((linear_world.ISSUES[n - 1]["description"], len(self.sent())), (before, sent))

    def test_a_text_is_replaced_only_when_it_is_the_one_this_thread_last_read(self):
        fc_linearagent._memory().clear()
        self.refused("Read ENG-2 first")
        self.gave(2)
        self.update("ENG-2", description="New\n")
        self.assertEqual(self.sent()[0]["description"], [{"type": "replace", "value": "New\n"}])
        self.refused("Read ENG-2 first")  # one reading is good for one edit
        self.gave(2, "as it was")
        other = threading.Thread(target=self.gave, args=(2,))
        other.start(); other.join()
        self.refused("^ENG-2 changed meanwhile, so nothing was written. Read it again and repeat the edit.$")

    def test_an_edit_made_from_an_earlier_reading_is_refused(self):
        linear_world.ISSUES[1]["description"] = "One\nA person's line\nTwo\n"
        for new, lost in (("One\nTwo\nMine\n", True), ("One\nA person's line\nMine\n", False)):  # the second keeps what came between the readings
            self.gave(2, "One\nTwo\n")
            self.gave(2)
            self.refused("changed meanwhile", new=new) if lost else self.update(uid(9, 2), description=new)
        self.gave(2, "One\nA person's line\nTwo\n")  # Linear still serves the text from before that edit
        self.gave(2)
        self.update(uid(9, 2), description="One\n")

    def test_a_text_that_reads_as_empty_is_replaced_only_when_it_is(self):
        real, tickets = linear_world.ISSUES[1]["description"], linear_world._tickets
        def odd(change):
            def answer(a):
                out = tickets(a)
                if a["selectByType"]["Issue"].get("description") is True:
                    change(out["entities"][0])
                return out
            return answer
        for change in (lambda row: row.pop("description"), lambda row: row.update(description=None), lambda row: row.update(description="")):
            self.gave(2, "")
            self.ask.kit.answers["RetrieveEntities"] = odd(change)
            self.refused("changed how its tools work")
        self.assertEqual(linear_world.ISSUES[1]["description"], real)
        self.ask.kit.answers["RetrieveEntities"] = tickets
        self.gave(6)
        self.update(uid(9, 6), description="Its first text")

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
        with self.assertRaisesRegex(RuntimeError, "^ENG-2 can have only one label of a group, and this would give it two .it has Story., so nothing was written"):
            self.update(uid(9, 2), addedLabelIds=[task])
        with self.assertRaisesRegex(RuntimeError, "^A ticket can have only one label of a group"):
            self.ask(self.CREATE, {"in": {**self.NEW, "labelIds": [story, task]}})
        self.assertEqual(self.sent() + self.sent("CreateIssue"), [])
        self.update(uid(9, 2), removedLabelIds=[story], addedLabelIds=[task])
        self.assertEqual(self.sent()[0]["labels"], [{"type": "remove", "ids": [story]}, {"type": "add", "ids": [task]}])

    def writers(self):
        """Every command that replaces a ticket's text, run as it is run in compose, its other reads and models put aside."""
        proj, notes = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp()) / "notes.md"
        notes.write_text("## Notes\n\nMine\n")
        (proj / "results").mkdir()
        task = {"id": "T2", "linear": "ENG-4", "linear_state": "Todo", "protected": [], "files": [], "test": "true"}
        stored = {"feature": {"id": "ENG-1"}, "tasks": [task], "issues": {"ENG-4": {"description": ""}}}
        (proj / "results" / "tasks.json").write_text(json.dumps(stored))
        flags = type("Flags", (), {"__getattr__": lambda self, name: None})()
        flags.target, flags.any_project, flags.section, flags.file, flags.repo = ["ENG-2"], True, "## Notes", str(notes), str(proj)
        def decide():
            id, _, body = fc_decide.read_map("ENG-2")
            fc_decide.write_map(id, body, body + "\nMine\n")
        def repos():
            id, ident, body = fc_decide.read_map("ENG-2")
            fc_repolist.write_task({"id": id, "identifier": ident, "description": body}, body + "\nMine\n")
        was = linear_world.ISSUES[1]["description"]
        return {"decide": decide, "repo list": repos, "route": lambda: fc_route.write_description("ENG-2", lambda text: text + "\nMine\n"),
                "quick": lambda: fc_quick.cmd_quick(SimpleNamespace(repo=str(proj), ids=["T2"], project="p")),
                "regress": lambda: fc_regress.pin_test(proj, {**task, "linear": "ENG-4"}, ["tests/t.py"], "true") or self.fail("said on the screen"),
                "readiness": lambda: fc_readiness.story_readiness(str(proj), "ENG-5"), "evidence": lambda: fc_evidence.refresh(proj, "ENG-2", lambda issue: []),
                "plan link": lambda: fc_linear.linear_plan("ENG-1"), "update": lambda: fc_linear_cmd.verb_update(flags),
                "undo": lambda: fc_change.linear_restore("ENG-2", {"description": "Mine\n"}, was)}

    def through_the_door(self):
        """What the commands ask goes through the door; the documents, and until the join the reading of one ticket, come from the made-up workspace."""
        def issue(door, field):
            row = fc_linearagent.found(door, "Issue", field.arguments["id"], {"description": True})
            fc_linearagent.gave("Issue", row["id"], row["description"])
            return {**linear_world.full(linear_world._by(linear_world.ISSUES, row["id"])), "description": row["description"]}
        def ask(query, variables):
            if "documentCreate" in query:
                return {"documentCreate": {"document": {"id": "d", "title": "Plan", "url": "https://example.com/plan", "content": fc_linear.fc_plan.plan_skeleton()}}}
            return {} if "documentUpdate" in query else fc_linearagent.answer(self.ask.path, "acme", query, variables, time.monotonic() + 60)
        key = next(iter(self.ask.kit.live)).split()[1]
        gap = [{"issue": "ENG-5", "item": "a gap", "question": "Which card?"}]
        for where, name, stand_in in ((fc_linear, "linear_gql", ask), (fc_linear, "linear_pages", lambda *a: []), (fc_core, "project_dir", lambda a: Path(a.repo)), (fc_evidence, "on_github", lambda p: False),
                                      (fc_policy, "read_policies", lambda repo: ([], None)), (fc_route, "route_tasks", lambda *a, **k: None), (fc_readiness, "gates", lambda chain: gap),
                                      (fc_linear_cmd, "drop_get_cache", lambda a: None), (fc_linear_cmd, "SETTLE_SECONDS", 0), (fc_linearmcp, "SPACING", 0), (fc_config, "LINEAR_KEY", key)):
            p = mock.patch.object(where, name, stand_in); p.start(); self.addCleanup(p.stop)
        for p in (mock.patch.dict(fc_linearagent.ROOTS, {("query", "issue"): fc_linearagent.ROOTS.get(("query", "issue"), issue)}), mock.patch.dict(fc_signlinear.TOKENS, {key: "acme"})):
            p.start(); self.addCleanup(p.stop)

    def test_no_writer_of_a_text_loses_a_line_a_person_adds_meanwhile(self):
        """A person adds a line before one of its reads, before each, and while its write is turned away and sent again."""
        self.through_the_door()
        kit, tickets, added = self.ask.kit, linear_world.ISSUES, []
        tickets[3]["description"] = "```compose\nid: T2\ntest: true\n```\n"
        real, before = kit.mcp, linear_world.copy.deepcopy(linear_world.DATA)
        def run(write, when):
            linear_world.put(before)
            fc_linearagent._memory().clear()
            added.clear()
            count = {"reads": 0, "writes": 0}
            def person():
                added.append(f"a person's line {len(added)}")
                for ticket in tickets:
                    ticket["description"] += f"\n{added[-1]}\n"
            def mcp(method, headers, sent):
                if headers["Authorization"] in kit.live and method == "tools/call":
                    what = "reads" if sent["params"]["name"] != "UpdateIssue" else "writes"
                    if what == "writes" and when == "turned away" and not count[what]:
                        kit.live.clear()
                        person()
                    elif what == "reads" and when in (count[what], "every"):
                        person()
                    count[what] += 1
                return real(method, headers, sent)
            with mock.patch.object(kit, "mcp", mcp), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                try:
                    write()
                    ended = None
                except (SystemExit, RuntimeError, OSError, AssertionError) as e:
                    ended = str(e)
            return count["reads"], ended, [t["description"] for t in tickets]
        for name in self.writers():
            write = lambda: self.writers()[name]()
            reads, ended, texts = run(write, None)
            self.assertNotEqual((name, texts), (name, [t["description"] for t in before[0]]))
            self.assertIsNone(ended, name)
            for when in (*range(reads), "every", "turned away"):
                with self.subTest(name, when=when):
                    _, ended, texts = run(write, when)
                    self.assertTrue(added)
                    self.assertEqual([line for line in added for text in texts if line not in text], [])
                    self.assertNotRegex(str(ended), "Traceback")

    def test_a_refused_decision_ends_in_a_sentence(self):
        self.through_the_door()
        id, _, body = fc_decide.read_map("ENG-2")
        linear_world.ISSUES[1]["description"] += "A person's line\n"
        with self.assertRaisesRegex(SystemExit, "^not recorded: ENG-2 changed meanwhile, so nothing was written"):
            fc_decide.write_map(id, body, body + "Mine\n")
        fc_decide.read_map("ENG-2")
        with mock.patch.object(fc_linear_cmd, "await_write", side_effect=fc_decide.fc_linearlock.LostWrite("not shown")), self.assertRaisesRegex(SystemExit, "^it may have been recorded: not shown"):
            fc_decide.write_map(id, body, body + "Mine\n")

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

    def test_a_lost_removal_of_the_only_relation_is_told_as_it_is(self):
        self.ask.kit.faults = [None, "cut"]
        with self.assertRaisesRegex(ConnectionError, "^Linear's answer to a write was lost.*repeating it$"):
            self.unblock(3, 4)

    def test_an_interrupt_between_the_two_steps_says_what_may_be_missing(self):
        linear_world.OTHERS.append(("related", uid(9, 2), uid(9, 5)))
        real, said = fc_linearagent.Door.write, io.StringIO()
        def write(door, tool, arguments):
            if "isRelatedTo" in arguments["issueRelations"][0]:
                raise KeyboardInterrupt
            return real(door, tool, arguments)
        with mock.patch.object(fc_linearagent.Door, "write", write), contextlib.redirect_stderr(said), self.assertRaises(KeyboardInterrupt):
            self.unblock(2, 5)
        self.assertIn("add it if it is: ENG-2 is related to ENG-5", said.getvalue())

    # ---------- group: comments, projects, milestones, documents ----------


if __name__ == "__main__":
    unittest.main()
