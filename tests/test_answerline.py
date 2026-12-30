import hermetic  # first: no test sees the real home
import importlib.machinery, importlib.util, os, sys, unittest
from pathlib import Path
os.environ["HERDR_ENV"] = ""

_spec = importlib.util.spec_from_loader("fc", importlib.machinery.SourceFileLoader("fc", str(Path(__file__).resolve().parents[1] / "bin" / "compose.py")))
fc = importlib.util.module_from_spec(_spec)
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
_spec.loader.exec_module(fc)
import fc_answerline

AT = "2026-01-02 03:04:05"


def row(at, **fields):
    return {"at": at, "state": "needs-user", "message": "Which database?", **fields}


def answered(to, **fields):
    return {"to": to, "state": "needs-user", "question": "Which database?", "reply": "use SQLite", "ids": [], **fields}


class Answerline(unittest.TestCase):
    def test_a_plain_answered_row_gives_the_answered_line_and_a_row_without_answered_gives_none(self):
        self.assertIsNone(fc_answerline.line("hw-worker", row(AT)))
        self.assertEqual(fc_answerline.line("hw-worker", row(AT, answered=answered(AT))),
                         "event crew=hw-worker answered=directly  (a person answered hw-worker in its own terminal. "
                         "It asked: 'Which database?'. They said: 'use SQLite'. "
                         "hw-worker has the answer and goes on: do not send it again and do not ask them again. "
                         "If their words do not answer it, the question is still open.)")

    def test_ids_add_the_compose_decide_sentence_and_blocked_says_it_was_stopped_by(self):
        line = fc_answerline.line("hw-worker", row(AT, answered=answered(AT, ids=["Q1", "Q2"])))
        self.assertTrue(line.endswith("the question is still open. If they do, record it for Q1, Q2 with compose decide, quoting their words.)"))
        blocked = fc_answerline.line("hw-worker", row(AT, state="blocked", answered=answered(AT, state="blocked", ids=["Q1"])))
        self.assertIn("It was stopped by: 'Which database?'.", blocked)
        self.assertNotIn("It asked:", blocked)

    def test_a_stays_row_gives_the_wrote_line_and_news_keeps_its_question(self):
        q = row("2026-01-02 03:04:05")
        wrote = row("2026-01-02 03:05:05", state="working", message="still going", answered=answered(q["at"], ids=["Q1"], stays=True))
        self.assertEqual(fc_answerline.line("hw-worker", wrote),
                         "event crew=hw-worker wrote=directly  (a person wrote to hw-worker in its own terminal while its question waits. "
                         "It asked: 'Which database?'. They wrote: 'use SQLite'. "
                         "If that is the answer, record it for Q1 with compose decide, quoting their words; the question waits until then. "
                         "Do not send it to hw-worker again.)")
        self.assertEqual(fc_answerline.news([q, wrote]), [q, wrote])

    def test_news_drops_a_row_whose_answer_follows_and_keeps_one_nothing_answered(self):
        q1 = row("2026-01-02 03:04:05")
        a1 = row("2026-01-02 03:05:05", state="working", message="answered in its own terminal", answered=answered(q1["at"]))
        q2 = row("2026-01-02 03:06:05", message="Which payment provider?")
        self.assertEqual(fc_answerline.news([q1, a1, q2]), [a1, q2])

    def test_news_keeps_a_working_row_an_answered_to_names_and_drops_the_needs_user_question_it_names(self):
        work = row("2026-01-02 03:04:05", state="working", message="still going")
        pick = row("2026-01-02 03:05:05", state="working", message="picked in the question box",
                   answered=answered(work["at"], state="working"))
        q = row("2026-01-02 03:06:05")
        told = row("2026-01-02 03:07:05", state="working", message="answered", answered=answered(q["at"]))
        self.assertEqual(fc_answerline.news([work, pick, q, told]), [work, pick, told])
    def test_a_row_whose_answered_lacks_to_state_or_ids_never_raises(self):
        q = row("2026-01-02 03:04:05")
        bare = row("2026-01-02 03:05:05", state="working", message="answered in its own terminal",
                   answered={"question": "Which database?", "reply": "use SQLite"})
        self.assertEqual(fc_answerline.line("hw-worker", bare),
                         "event crew=hw-worker answered=directly  (a person answered hw-worker in its own terminal. "
                         "It asked: 'Which database?'. They said: 'use SQLite'. "
                         "hw-worker has the answer and goes on: do not send it again and do not ask them again. "
                         "If their words do not answer it, the question is still open.)")
        self.assertEqual(fc_answerline.news([q, bare]), [q, bare])


if __name__ == "__main__":
    unittest.main()
