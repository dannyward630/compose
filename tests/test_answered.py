import hermetic  # first: no test sees the real home
import importlib.machinery, importlib.util, json, os, shutil, sys, tempfile, time, unittest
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
        self.typed = mock.patch.object(fc_answered.fc_compactlog, "was_typed", return_value=False)
        self.was_typed = self.typed.start()
        self.addCleanup(self.typed.stop)

    def report(self, **row):
        self.status.write_text(json.dumps({"at": AT, "state": "needs-user", "message": "Which database? Q1", **row}) + "\n")

    def rows(self):
        return [json.loads(line) for line in self.status.read_text().splitlines()]

    def answer(self, prompt="use SQLite"):
        return fc_answered.answer(self.proj, "hw-worker", "w1:p1", prompt)

    def test_a_question_with_no_asked_gets_the_reply_as_a_row_and_its_item_closes(self):
        self.report()
        fc_waiting.open_item(self.proj, "answer", KEY, "Which database?", ids=["Q1"])
        self.assertTrue(self.answer("use\nSQLite"))
        last = self.rows()[-1]
        self.assertEqual((last["state"], last["message"]), ("working", "answered in its own terminal"))
        self.assertEqual(last["answered"], {"to": AT, "state": "needs-user", "question": "Which database? Q1", "reply": "use SQLite", "ids": fc_answered.fc_ask.question_ids("Which database? Q1")})
        self.assertEqual(fc_waiting.open_items(self.proj), [])

    def test_words_compose_typed_into_the_pane_since_the_report_are_not_a_reply(self):
        self.report()
        self.was_typed.return_value = True
        self.assertFalse(self.answer())
        self.assertEqual(len(self.rows()), 1)
        pane, text, since = self.was_typed.call_args[0]
        self.assertEqual((pane, text), ("w1:p1", "use SQLite"))
        self.assertEqual(since, time.strftime(fc_answered.fc_compactlog.TIME_FORMAT, time.gmtime(fc_answered.fc_core.report_time(AT))))

    def test_nothing_changes_for_an_asked_report_no_question_or_words_that_are_not_a_reply(self):
        fc_waiting.open_item(self.proj, "answer", KEY, "Which database?")
        for row, prompt in (({"asked": "imports"}, "use SQLite"), ({"state": "working"}, "use SQLite"), ({}, "  "), ({}, "/compact"),
                            ({}, fc_transcript.MACHINE_PREFIXES[0] + " notice")):
            self.report(**row)
            before = self.status.read_text()
            self.assertFalse(self.answer(prompt), (row, prompt))
            self.assertEqual(self.status.read_text(), before)
        self.assertEqual(len(fc_waiting.open_items(self.proj)), 1)

    def test_a_team_leads_open_item_with_ids_stays_open_and_gets_a_stays_row(self):
        self.report(state="working", message="still going")
        fc_waiting.open_item(self.proj, "answer", KEY, "Which database?", ids=["Q1"])
        self.assertTrue(self.answer())
        last = self.rows()[-1]
        self.assertEqual((last["state"], last["message"]), ("working", "still going"))
        self.assertEqual((last["answered"]["ids"], last["answered"]["stays"], last["answered"]["to"]), (["Q1"], True, AT))
        self.assertEqual(len(fc_waiting.open_items(self.proj)), 1)


if __name__ == "__main__":
    unittest.main()
