import hermetic  # first: no test sees the real home
import importlib.machinery, importlib.util, json, os, sys, unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock
# tests/test_modules.py fails a test file without the next line
os.environ["HERDR_ENV"] = ""
_spec = importlib.util.spec_from_loader("fc", importlib.machinery.SourceFileLoader("fc", str(Path(__file__).resolve().parents[1] / "bin" / "compose.py")))
fc = importlib.util.module_from_spec(_spec)
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
_spec.loader.exec_module(fc)
import fc_access, fc_claude, fc_config, fc_core


class Access(unittest.TestCase):
    def setUp(self):
        for k in ("CLAUDECODE", "COMPOSE_HARNESS"):  # the suite run by an agent is not one here
            os.environ.pop(k, None)
        self.home = Path(os.environ["HOME"])
        config = mock.patch.object(fc_config, "CONFIG_PATH", self.home / ".compose" / "config.json"); config.start(); self.addCleanup(config.stop)
        self.shop = self.home / "shop"; self.shop.mkdir()
        self.claude = self.home / ".claude.json"
        self.claude.write_text(json.dumps({"projects": {}}))

    def entry(self, folder):
        return json.loads(self.claude.read_text())["projects"].get(str(folder), {}).get("hasTrustDialogAccepted")

    def records(self):
        return [f["path"] for f in fc_access.show()["folders"]]

    def run_cmd(self, action, value=None):
        fc_access.cmd_access(Namespace(action=action, value=value, folder=None))

    def test_the_level_is_the_default_until_set_and_only_the_two_levels_are_taken(self):
        self.assertEqual(fc_access.show(), {"level": "full", "chosen": False, "folders": []})
        fc_config.write_config({"workspace": "w", "workspaces": {"w": {}}})
        with mock.patch("sys.stdout"): self.run_cmd("set", "checked")
        self.assertEqual((fc_access.show()["level"], fc_access.show()["chosen"], fc_config.read_config()["workspace"]), ("checked", True, "w"))
        with self.assertRaises(SystemExit) as c: self.run_cmd("set", "sometimes")
        self.assertIn("'sometimes'", c.exception.code)
        self.assertEqual(fc_config.read_config()["access"], "checked")

    def test_trust_writes_both_records_and_untrust_takes_both_back(self):
        fc_access.trust(self.shop)
        fc_access.trust(self.shop)  # again, when Claude Code now trusts it: compose still knows the entry is its own
        self.assertEqual((self.entry(self.shop), self.records()), (True, [str(self.shop)]))
        self.assertEqual(fc_access.show(str(self.shop))["folder"], {"path": str(self.shop), "trusted": True, "problem": None})
        fc_access.untrust(self.shop)
        self.assertEqual((self.entry(self.shop), self.records()), (False, []))
        with self.assertRaisesRegex(ValueError, "no record"): fc_access.untrust(self.shop)

    def test_trust_claude_code_gave_itself_is_never_taken_back(self):
        self.claude.write_text(json.dumps({"projects": {str(self.shop): {"hasTrustDialogAccepted": True}}}))
        fc_access.trust(self.shop)
        fc_access.untrust(self.shop)
        self.assertEqual((self.entry(self.shop), self.records()), (True, []))

    def test_without_claude_json_only_compose_records_it(self):
        self.claude.unlink()
        fc_access.trust(self.shop)
        self.assertEqual((self.claude.exists(), self.records()), (False, [str(self.shop)]))

    def test_a_failed_write_records_nothing_and_keeps_an_existing_record(self):
        with mock.patch.object(fc_claude, "keep_trust", return_value=False):
            with self.assertRaisesRegex(ValueError, "were busy, so .*shop was not trusted"): fc_access.trust(self.shop)
        self.assertEqual(self.records(), [])
        fc_access.trust(self.shop)
        (self.home / ".claude.json.lock").mkdir()  # a running session holds the lock
        with mock.patch.object(fc_claude.time, "sleep"), self.assertRaisesRegex(ValueError, "still trusted"):
            fc_access.untrust(self.shop)
        self.assertEqual((self.entry(self.shop), self.records()), (True, [str(self.shop)]))

    def test_the_home_folder_what_is_above_it_a_repo_at_home_and_a_missing_folder_are_refused(self):
        for folder in (self.home, self.home.parent):
            with self.assertRaisesRegex(ValueError, "^Pick a folder inside your home folder.$"): fc_access.trust(folder)
        with self.assertRaisesRegex(ValueError, "no folder"): fc_access.trust(self.home / "gone")
        with mock.patch.object(fc_core, "main_checkout", return_value=self.home):
            with self.assertRaisesRegex(ValueError, "belongs to a repo in your home folder"): fc_access.trust(self.shop)
            self.assertIn("repo in your home folder", fc_access.show(str(self.shop))["folder"]["problem"])
        self.assertEqual((self.records(), json.loads(self.claude.read_text())), ([], {"projects": {}}))

    def test_an_agent_cannot_give_itself_access_or_trust(self):
        for env in ({"COMPOSE_ROLE": "builder"}, {"CLAUDECODE": "1"}):
            for action, value in (("set", "full"), ("trust", str(self.shop)), ("untrust", str(self.shop))):
                with mock.patch.dict(os.environ, env), self.assertRaises(SystemExit) as c: self.run_cmd(action, value)
                self.assertTrue(c.exception.code.startswith("This is the person's to decide"), c.exception.code)
        self.assertEqual((fc_config.read_config(), self.records(), self.entry(self.shop)), ({}, [], None))


if __name__ == "__main__":
    unittest.main()
