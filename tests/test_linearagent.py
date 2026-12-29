import hermetic  # first: no test sees the real home
import os, sys, threading, time, unittest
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

    # ---------- group: comments, projects, milestones, documents ----------


if __name__ == "__main__":
    unittest.main()
