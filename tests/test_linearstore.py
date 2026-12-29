import hermetic  # first: no test sees the real home
import errno, fcntl, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: sys.modules.pop(_m, None)
import fc_auth, fc_linearstore

PROJECT = "00000007-0000-4000-8000-000000000001"


class Shared(unittest.TestCase):
    """The store of a project's issues, over a made-up Linear: `issues` holds each one whole, `asked` the ids whose texts were read."""
    def setUp(self):
        self.path, self.asked, self.lists = Path(tempfile.mkdtemp()) / "auth.json", [], []
        self.sign_in("one")
        self.issues = {f"i{n}": {"id": f"i{n}", "identifier": f"ENG-{n}", "updatedAt": f"2026-12-01T08:00:{n:02}.000Z", "label": "old", "description": f"Text {n}"} for n in range(25)}

    def sign_in(self, access):
        fc_auth.write_auth(self.path, {"oauth": {"acme": {"linear": {"access": access}}}} if access else {})

    def store(self, **more):
        def listed(by, direction, enough):
            self.lists.append(enough and "changes")
            out = []
            for row in sorted(self.issues.values(), key=lambda row: row["updatedAt"], reverse=True):
                out.append({k: v for k, v in row.items() if k != "description"})
                if enough and enough(out[-1]):
                    break
            return out
        def read(ids, names):
            if names:
                self.asked += ids
            return [i in self.issues and {k: v for k, v in self.issues[i].items() if k in ("id", "identifier", "updatedAt", "label", *names)} or None for i in ids]
        return fc_linearstore.Store(self.path, "acme", PROJECT, {"facts": True}, listed, read, **more)

    def test_a_write_is_noticed_whatever_goes_wrong_when_it_is_noted(self):
        full = OSError(errno.ENOSPC, "No space left on device")
        cuts = {"nothing": (), "a full disk": ("write",), "and it cannot be emptied": ("write", "ftruncate")}
        for n, (what, broken) in enumerate(cuts.items()):
            with self.subTest(what):
                self.store()
                self.issues["i1"]["label"] = f"new {n}"  # no updatedAt tells of it
                patches = [mock.patch.object(fc_linearstore.os, name, side_effect=full) for name in broken]
                for p in patches: p.start()
                try:
                    fc_linearstore.forget(self.path, "acme", ["eng-1"])
                finally:
                    for p in patches: p.stop()
                self.assertEqual(self.store().rows["i1"]["label"], f"new {n}")

    def test_noting_a_write_waits_for_nobody(self):
        self.store()
        for lock in self.path.parent.glob("linear-issues/*.lock"):
            held = open(lock)
            self.addCleanup(held.close)
            fcntl.flock(held, fcntl.LOCK_EX)
        start = time.monotonic()
        fc_linearstore.forget(self.path, "acme", ["i1"])
        self.assertLess(time.monotonic() - start, 1)

    def test_texts_outlive_the_ten_minutes_and_nothing_else_does(self):
        self.store().fill(list(self.issues), ("description",))
        self.issues["i1"].update(label="new")
        self.issues["i2"].update(description="New", updatedAt="2026-12-02T08:00:00.000Z")
        self.asked.clear()
        with mock.patch.object(fc_linearstore, "KEEP_SECONDS", 0):
            later = self.store()
            later.fill(list(self.issues), ("description",))
        self.assertEqual((later.rows["i1"]["label"], later.rows["i2"]["description"], self.asked), ("new", "New", ["i2"]))

    def test_nothing_is_kept_for_another_sign_in(self):
        self.store().fill(["i1"], ("description",))
        self.sign_in("two")
        self.assertNotIn("description", self.store().rows["i1"])
        self.assertEqual(self.lists, [None, None])

    def test_two_that_read_at_once_both_keep_what_they_read(self):
        one, two = self.store(), self.store()
        one.fill(["i1", "i2"], ("description",))
        two.fill(["i3"], ("description",))
        one.fill(["i4"], ("description",))
        self.asked.clear()
        self.store().fill(["i1", "i2", "i3", "i4"], ("description",))
        self.assertEqual(self.asked, [])

    def test_what_was_read_before_the_time_ran_out_is_kept(self):
        store = self.store()
        read, store.read = store.read, lambda ids, names: read(ids, names) if len(self.asked) < 20 else self.fail("the time ran out")
        with self.assertRaises(AssertionError):
            store.fill(list(self.issues), ("description",))
        self.asked.clear()
        self.store().fill(list(self.issues), ("description",))
        self.assertEqual(len(self.asked), 5)

    def test_a_write_noted_while_another_reads_is_not_lost_when_that_one_saves(self):
        self.store()
        slow = self.store()
        slow.fill(["i1"], ("description",))
        self.issues["i1"].update(label="new", description="New")
        fc_linearstore.forget(self.path, "acme", ["i1"])
        self.store()
        slow.fill(["i2"], ("description",))
        later = self.store()
        later.fill(["i1"], ("description",))
        self.assertEqual((later.rows["i1"]["label"], later.rows["i1"]["description"]), ("new", "New"))

    def test_a_file_that_is_not_a_store_is_read_over(self):
        for text in ("[]", "null", "{", '{"who": 1, "rows": []}'):
            with self.subTest(text):
                self.store()
                [file] = self.path.parent.glob("linear-issues/*.json")
                file.write_text(text)
                self.assertEqual(len(self.store().rows), 25)
                self.store()
                self.assertEqual(self.lists[-1], "changes")

    def test_an_issue_that_is_gone_is_not_asked_for_again(self):
        store = self.store()
        store.gone(["i1"])
        self.assertNotIn("i1", self.store().rows)

    def test_signing_out_leaves_nothing_and_nobody_puts_it_back(self):
        reading, folder = self.store(), self.path.parent / "linear-issues"
        (folder / f"{'0' * 16}-{PROJECT}.json").write_text("{}")
        self.sign_in(None)
        fc_linearstore.drop(self.path, "acme")
        reading.fill(["i1"], ("description",))
        self.assertEqual([p.name for p in folder.glob("*.json")], [f"{'0' * 16}-{PROJECT}.json"])
        fc_linearstore.drop(self.path)
        self.assertEqual([p for p in folder.glob("*") if p.stat().st_size], [])


if __name__ == "__main__":
    unittest.main()
