import hermetic  # first: no test sees the real home
import importlib.machinery, importlib.util, io, json, os, runpy, shutil, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

_spec = importlib.util.spec_from_loader("fc", importlib.machinery.SourceFileLoader("fc", str(Path(__file__).resolve().parents[1] / "bin" / "compose.py")))
fc = importlib.util.module_from_spec(_spec)
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
_spec.loader.exec_module(fc)
import fc_answered, fc_transcript, fc_waiting

AT = "2026-01-02 03:04:05"
KEY = f"report:hw-worker:{AT}"


class Answered(unittest.TestCase):
    def setUp(self):
        self.proj = Path(tempfile.mkdtemp()) / "hw"
        (self.proj / "results" / "crew").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.proj.parent, True)
        self.status = self.proj / "results" / "crew" / "hw-worker.status"
        config = mock.patch.object(fc_answered.fc_config, "CONFIG_PATH", self.proj.parent / "home" / "config.json")  # the log of typed prompts is beside it
        config.start()
        self.addCleanup(config.stop)

    def report(self, **row):
        self.status.write_text(json.dumps({"at": AT, "state": "needs-user", "message": "Which database? Q1", **row}) + "\n")

    def rows(self):
        return [json.loads(line) for line in self.status.read_text().splitlines()]

    def answer(self, prompt="use SQLite"):
        return fc_answered.answer(self.proj, "hw-worker", "w1:p1", prompt)

    AGENT = "hw-a"

    def crew(self):
        (self.proj / "results" / "crew" / "hw-worker.json").write_text(json.dumps({"agent": self.AGENT}))

    def box_item(self, agent=AGENT):
        fc_waiting.open_item(self.proj, "attend", f"agent:{agent}", f"{agent} waits at a prompt: Which database?")

    def picked(self, response=None, keys=(), ev=None):
        response = {"questions": ["Which database?", "Which cache?"], "answers": {"Which database?": "SQLite", "Which cache?": "Redis"}} if response is None else response
        ev = {"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion", "tool_response": response} if ev is None else ev
        with mock.patch.object(fc_answered.fc_compactlog, "read", return_value=list(keys)) as read:
            self.hook(ev)
        return read

    def test_a_question_with_no_asked_gets_the_reply_as_a_row_and_its_item_closes(self):
        self.report()
        fc_waiting.open_item(self.proj, "answer", KEY, "Which database?", ids=["Q1"])
        self.assertTrue(self.answer("use\nSQLite"))
        last = self.rows()[-1]
        self.assertEqual((last["state"], last["message"]), ("working", "answered in its own terminal"))
        self.assertEqual(last["answered"], {"to": AT, "state": "needs-user", "question": "Which database? Q1", "reply": "use SQLite", "ids": fc_answered.fc_ask.question_ids("Which database? Q1")})
        self.assertEqual(fc_waiting.open_items(self.proj), [])

    def test_a_prompt_compose_typed_is_never_a_reply_and_uses_up_its_entry(self):
        self.report()  # the prompt queued while the teammate worked: it was typed long before the question
        with mock.patch.object(fc_answered.fc_compactlog.time, "gmtime", return_value=time.gmtime(0)):
            fc_answered.fc_compactlog.typed("w1:p1", "use SQLite")
        self.assertFalse(self.answer())
        self.assertEqual(len(self.rows()), 1)
        self.assertTrue(self.answer())  # the same words again are the person's

    def test_an_answered_question_may_be_asked_again_and_the_reminder_is_not_spent(self):
        ask = "HW-1: 1 question Q1; recommendation SQLite"
        with mock.patch.object(fc_answered.fc_ask, "map_bodies", return_value={}):
            for reply in ("one sec", "still looking"):
                self.report(message=fc_answered.fc_ask.ask_gate(self.proj, ask))
                self.assertTrue(self.answer(reply))
            fc_answered.fc_ask.ask_gate(self.proj, ask)
            self.assertRaises(fc_answered.fc_ask.Refused, fc_answered.fc_ask.ask_gate, self.proj, ask)  # not answered since

    def test_a_prompt_taken_while_nothing_waits_does_not_hide_a_later_reply(self):
        self.report(state="working")
        fc_answered.fc_compactlog.typed("w1:p1", "yes")
        self.assertFalse(self.answer("yes"))
        self.report()
        fc_answered.fc_compactlog.typed("hw-worker", "yes")  # the host could not say its pane
        self.assertFalse(self.answer("yes"))
        self.assertTrue(self.answer("yes"))

    def test_a_reply_that_starts_with_a_path_counts_a_cut_one_says_so_and_a_configured_key_is_not_kept(self):
        self.report()
        self.assertTrue(self.answer("/Users/me/spec.pdf is the one"))
        self.report()
        self.assertTrue(self.answer("x" * 5000))
        self.assertTrue(self.rows()[-1]["answered"]["reply"].endswith("[cut here: compose crew read shows the rest]"))
        self.report()
        with mock.patch.object(fc_answered.fc_config, "apply_config", side_effect=lambda **kw: fc_answered.fc_core.SECRET_VALUES.add("not-a-real-key")):
            self.addCleanup(fc_answered.fc_core.SECRET_VALUES.discard, "not-a-real-key")
            self.assertTrue(self.answer("take not-a-real-key"))
        self.assertNotIn("not-a-real-key", self.status.read_text())

    def test_nothing_changes_for_an_asked_report_no_question_or_words_that_are_not_a_reply(self):
        fc_waiting.open_item(self.proj, "answer", KEY, "Which database?")
        for row, prompt in (({"asked": "imports"}, "use SQLite"), ({"state": "working"}, "use SQLite"), ({}, "  "), ({}, "/compact"),
                            ({}, fc_transcript.MACHINE_PREFIXES[0] + " notice")):
            self.report(**row)
            before = self.status.read_text()
            self.assertFalse(self.answer(prompt), (row, prompt))
            self.assertEqual(self.status.read_text(), before)
        self.assertEqual(len(fc_waiting.open_items(self.proj)), 1)

    def test_a_reply_after_later_reports_closes_the_newest_question_that_waits_and_leaves_the_last_report(self):
        self.report(at="2026-01-02 09:00:00", state="done", message="handoff is ready")
        for day, line in (("02", "Which cache? Q2"), ("01", "Which database? Q1")):
            fc_waiting.open_item(self.proj, "answer", f"report:hw-worker:2026-01-{day} 01:00:00", line, ids=[line[-2:]])
        self.assertTrue(self.answer())
        last = self.rows()[-1]
        self.assertEqual((last["at"], last["state"], last["message"]), ("2026-01-02 09:00:00", "done", "handoff is ready"))
        self.assertEqual(last["answered"], {"to": "2026-01-02 01:00:00", "state": "needs-user", "question": "Which cache? Q2", "reply": "use SQLite", "ids": ["Q2"]})
        self.assertEqual([i["ids"] for i in fc_waiting.open_items(self.proj)], [["Q1"]])

    def test_a_multi_line_question_is_stored_as_one_line(self):
        self.report(message="Which database?\nOr postgres? Q1")
        self.assertTrue(self.answer())
        self.assertEqual(self.rows()[-1]["answered"]["question"], "Which database? Or postgres? Q1")

    ENV = {"COMPOSE_TEAMMATE": "hw-worker", "COMPOSE_PROJECT": "hw", "COMPOSE_REPO": "/repo", "HERDR_PANE_ID": "w1:p1", "CLAUDE_CODE_ENTRYPOINT": "cli"}

    def hook(self, ev=None, env=ENV, project=None):
        ev = {"hook_event_name": "UserPromptSubmit", "prompt": "use SQLite"} if ev is None else ev
        with mock.patch.dict(os.environ, env), mock.patch.object(fc_answered.fc_core, "project_dir", return_value=self.proj, side_effect=project) as pd:
            fc_answered.hook(ev)
        return pd

    def test_a_teammates_prompt_is_recorded_and_closes_its_item(self):
        self.report()
        fc_waiting.open_item(self.proj, "answer", KEY, "Which database?", ids=["Q1"])
        pd = self.hook()
        self.assertEqual((pd.call_args[0][0].repo, pd.call_args[0][0].project), ("/repo", "hw"))
        self.assertEqual(self.rows()[-1]["answered"]["reply"], "use SQLite")
        self.assertEqual(fc_waiting.open_items(self.proj), [])

    def test_a_prompt_that_is_not_a_teammates_reply_records_nothing(self):
        self.report()
        fc_waiting.open_item(self.proj, "answer", KEY, "Which database?", ids=["Q1"])
        cases = [({"COMPOSE_TEAMMATE": ""}, None), ({"COMPOSE_PROJECT": ""}, None), ({"COMPOSE_REPO": ""}, None), ({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}, None),
                 ({}, {"hook_event_name": "PostToolUse", "prompt": "use SQLite"}), ({}, {"hook_event_name": "UserPromptSubmit", "prompt": None})]
        for extra, ev in cases:
            self.hook(ev, {**self.ENV, **extra})
        with mock.patch.object(fc_answered.fc_core, "session_id", return_value=None):
            self.hook()
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(fc_waiting.open_items(self.proj)), 1)

    def test_a_project_that_cannot_be_found_ends_quietly(self):
        self.report()
        self.hook(project=SystemExit("no project"))
        self.assertEqual(len(self.rows()), 1)

    def test_a_picked_choice_is_recorded_and_the_boxs_item_closes(self):
        self.report()
        self.crew()
        self.box_item()
        read = self.picked()
        last = self.rows()[-1]
        self.assertEqual(last["answered"], {"to": AT, "state": "needs-user", "question": "Which database?; Which cache?", "reply": "SQLite; Redis", "ids": []})
        self.assertEqual((last["state"], last["message"]), ("working", "answered in its own terminal"))
        self.assertNotEqual(last["at"], AT)
        self.assertEqual(fc_waiting.open_items(self.proj), [])
        self.assertAlmostEqual(read.call_args[1]["since"], time.time() - fc_answered.KEYS_SECONDS, delta=2)

    def test_a_pick_with_no_report_yet_starts_the_log(self):
        self.crew()
        self.picked({"questions": ["Which database?"], "answers": {"Which database?": "SQLite"}})
        last = self.rows()[-1]
        self.assertEqual((last["state"], last["message"]), ("working", "answered in its own terminal"))
        self.assertEqual(last["answered"], {"to": "", "state": "working", "question": "Which database?", "reply": "SQLite", "ids": []})

    def test_a_pick_with_questions_as_objects_records_their_question_text(self):
        self.report()
        self.crew()
        self.box_item()
        self.picked({"questions": [{"question": "Which database?"}, {"question": "Which cache?"}],
                     "answers": {"Which database?": "SQLite", "Which cache?": "Redis"}})
        self.assertEqual(self.rows()[-1]["answered"], {"to": AT, "state": "needs-user", "question": "Which database?; Which cache?", "reply": "SQLite; Redis", "ids": []})
        self.assertEqual(fc_waiting.open_items(self.proj), [])
        self.picked({"answers": {"Which cache?": "Redis"}})
        self.assertEqual(self.rows()[-1]["answered"]["question"], "Which cache?")

    def test_a_pick_over_a_needs_user_report_adds_no_needs_user_report(self):
        (self.proj / "results" / "crew" / "hw-worker.json").write_text(json.dumps({"agent": self.AGENT, "reports_to": "manager"}))
        self.report()
        self.box_item()
        fc_waiting.open_item(self.proj, "answer", KEY, "Which database?", ids=["Q1"])  # an ask that names a question closes by no later report
        self.assertIsNotNone(fc_waiting._report(self.proj, "hw-worker", AT, "needs-user", "Which database? Q1"))
        self.picked()
        last = self.rows()[-1]
        self.assertIsNone(fc_waiting._report(self.proj, "hw-worker", last["at"], last["state"], last["message"]))
        self.assertEqual(fc_waiting.open_items(self.proj), [])

    def test_a_pick_right_after_the_leads_keys_records_nothing(self):
        self.report()
        self.crew()
        self.box_item()
        self.picked(keys=[{"kind": "keys", "agent": self.AGENT}])
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(fc_waiting.open_items(self.proj)), 1)
        self.picked(keys=[{"kind": "keys", "agent": "someone else"}, {"kind": "typed", "agent": self.AGENT}])
        self.assertEqual(self.rows()[-1]["answered"]["reply"], "SQLite; Redis")
        self.assertEqual(fc_waiting.open_items(self.proj), [])

    def test_without_a_crew_file_the_teammates_name_is_the_agent(self):
        self.report()
        self.box_item("hw-worker")
        self.picked(keys=[{"kind": "keys", "agent": "hw-worker"}])
        self.assertEqual(len(self.rows()), 1)
        self.picked()
        self.assertEqual(self.rows()[-1]["answered"]["reply"], "SQLite; Redis")
        self.assertEqual(fc_waiting.open_items(self.proj), [])

    def test_an_event_without_an_answer_records_nothing(self):
        self.report()
        self.crew()
        self.box_item()
        for response in ({}, {"questions": ["Which database?"]}, {"answers": {}}, {"answers": None}):
            self.picked(response)
        self.picked(ev={"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_response": {"answers": {"Which database?": "SQLite"}}})
        self.picked(ev={"hook_event_name": "PostToolUse", "tool_response": {"answers": {"Which database?": "SQLite"}}})
        self.picked(ev={"hook_event_name": "PostToolUse", "tool_name": "AskUserQuestion"})
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual(len(fc_waiting.open_items(self.proj)), 1)

    def test_run_as_a_script_it_reads_the_event_from_stdin_and_exits_0(self):
        self.report()
        fc_waiting.open_item(self.proj, "answer", KEY, "Which database?", ids=["Q1"])
        stdin = io.StringIO(json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": "use SQLite"}))
        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(sys, "stdin", stdin), mock.patch.object(fc_answered.fc_core, "project_dir", return_value=self.proj):
            with self.assertRaises(SystemExit) as raised:
                runpy.run_path(fc_answered.__file__, run_name="__main__")
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(self.rows()[-1]["answered"]["reply"], "use SQLite")


if __name__ == "__main__":
    unittest.main()
