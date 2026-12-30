import hermetic  # first: no test sees the real home
import importlib.machinery, importlib.util, io, json, os, sys, unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock
# tests/test_modules.py fails a test file without the next line
os.environ["HERDR_ENV"] = ""
_spec = importlib.util.spec_from_loader("fc", importlib.machinery.SourceFileLoader("fc", str(Path(__file__).resolve().parents[1] / "bin" / "compose.py")))
fc = importlib.util.module_from_spec(_spec)
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
_spec.loader.exec_module(fc)
import fc_access, fc_accounts, fc_claude, fc_config, fc_core, fc_host


class Access(unittest.TestCase):
    def setUp(self):
        for k in ("CLAUDECODE", "COMPOSE_HARNESS", "CODEX_THREAD_ID", "PI_CODING_AGENT"):  # the suite run by an agent is not one here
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

    def run_cmd(self, action, value=None, folder=None):
        fc_access.cmd_access(Namespace(action=action, value=value, folder=folder))

    def test_the_level_is_the_default_until_set_and_only_the_two_levels_are_taken(self):
        self.assertEqual(fc_access.show(), {"level": "full", "chosen": False, "folders": []})
        with mock.patch("sys.stdout"): self.run_cmd("set", "checked")
        with self.assertRaises(SystemExit) as c: self.run_cmd("set", "sometimes")
        self.assertIn("'sometimes'", c.exception.code)
        self.assertEqual(fc_access.show(), {"level": "checked", "chosen": True, "folders": []})

    def test_one_file_of_this_mac_holds_the_level_and_the_folders_whatever_config_is_in_use(self):
        for platform, place in (("darwin", "Library/Application Support/Compose"), ("linux", ".local/share/compose")):
            with self.subTest(platform), mock.patch.object(sys, "platform", platform), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                self.run_cmd("set", "checked")
                self.run_cmd("trust", str(self.shop))
                self.run_cmd("set", "full")  # keeps the folders, as trust kept the level
                with mock.patch.object(fc_config, "CONFIG_PATH", self.home / "other" / "config.json"):
                    self.assertEqual((fc_access.show()["level"], self.records()), ("full", [str(self.shop)]))
                held = json.loads((self.home / place / "access.json").read_text())
                self.assertEqual((held["level"], list(held["folders"])), ("full", [str(self.shop)]))
                self.assertFalse((self.home / ".compose").exists())

    def test_under_a_home_that_is_not_the_accounts_set_and_show_say_that_full_does_not_count(self):
        for account, level, said in ((self.shop, "full", True), (self.home, "full", False), (self.shop, "checked", False)):
            for action, value in (("set", level), ("show", None)):
                with self.subTest(account=account, action=action, level=level), mock.patch.object(fc_access.fc_accessfile, "account_home", return_value=account), \
                        mock.patch("sys.stdout"), mock.patch("sys.stderr", io.StringIO()) as err: self.run_cmd(action, value)
                self.assertEqual("does not count" in err.getvalue(), said)

    def test_an_old_record_beside_the_config_counts_for_nothing_and_set_removes_it(self):  # an agent can write that folder
        old = fc_config.CONFIG_PATH.with_name("trusted.json")
        fc_config.write_config({"access": "full", "workspace": "w"})
        old.write_text(json.dumps({"folders": {str(self.shop): {"at": "x", "wrote": False}}}))
        lock = old.with_name("trusted.json.lock"); lock.touch()
        with mock.patch("sys.stdout", io.StringIO()) as out, mock.patch("sys.stderr", io.StringIO()) as err: self.run_cmd("show")
        self.assertEqual(json.loads(out.getvalue()), {"level": "full", "chosen": False, "folders": []})
        self.assertRegex(err.getvalue(), "config.json.*trusted.json.*counts for nothing")
        with mock.patch("sys.stdout"): self.run_cmd("set", "checked")
        self.assertEqual((fc_config.read_config(), old.exists(), lock.exists(), fc_access.show()["level"]), ({"workspace": "w"}, False, False, "checked"))

    def test_trust_writes_both_records_and_untrust_takes_both_back(self):
        fc_access.trust(self.shop)
        fc_access.trust(self.shop)  # again, when Claude Code now trusts it: compose still knows the entry is its own
        self.assertEqual((self.entry(self.shop), self.records()), (True, [str(self.shop)]))
        self.assertEqual(fc_access.show(str(self.shop))["folder"], {"path": str(self.shop), "trusted": True, "problem": None})
        fc_access.untrust(self.shop)
        self.assertEqual((self.entry(self.shop), self.records()), (False, []))
        with self.assertRaisesRegex(ValueError, "no record"): fc_access.untrust(self.shop)

    def test_a_listed_folder_can_be_untrusted_after_it_is_renamed_in_case_or_gone(self):
        for change in (lambda: self.shop.rename(self.home / "Shop"), lambda: (self.home / "Shop").rmdir()):
            fc_access.trust(self.shop)
            change()
            fc_access.untrust(self.records()[0])
            self.assertEqual((self.entry(self.shop), self.records()), (False, []))
            self.shop = self.home / "Shop"

    def test_untrust_follows_a_link_before_the_dots_after_it(self):
        web, other = self.home / "web", self.home / "work" / "web"
        for f in (web, other):
            f.mkdir(parents=True)
            fc_access.trust(f)
        (self.home / "link").symlink_to(self.home / "work" / "web")
        fc_access.untrust(f"{self.home}/link/../web")
        self.assertEqual(self.records(), [str(web)])

    def test_a_home_nobody_has_is_one_sentence(self):
        for args in (("trust", "~no-such-user/shop"), ("untrust", "~no-such-user/shop"), ("show", None, "~no-such-user/shop")):
            with self.assertRaises(SystemExit) as c: self.run_cmd(*args)
            self.assertEqual(c.exception.code, "There is no folder ~no-such-user/shop.")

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
        with mock.patch.object(fc_accounts.time, "sleep"), self.assertRaisesRegex(ValueError, "still trusted"):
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
        for env in ({"COMPOSE_ROLE": "builder"}, {"CLAUDECODE": "1"}, {"PI_CODING_AGENT": "true"}):
            for action, value in (("set", "full"), ("trust", str(self.shop)), ("untrust", str(self.shop))):
                with mock.patch.dict(os.environ, env), self.assertRaises(SystemExit) as c: self.run_cmd(action, value)
                self.assertTrue(c.exception.code.startswith("This is the person's to decide"), c.exception.code)
        self.assertEqual((fc_config.access_file().exists(), self.entry(self.shop)), (False, None))

    def test_a_file_of_the_wrong_shape_is_named_in_one_sentence_and_nothing_is_written(self):
        records, shop = fc_config.access_file(), str(self.shop)
        records.parent.mkdir(parents=True)
        held = lambda folders, level=None: json.dumps({"level": level, "folders": folders})
        for path, text, action in ((records, held([]), "show"), (records, held(None), "trust"), (records, held({}, "ask"), "set"), (records, '{"folders": {}}', "show"),
                                   (records, held({shop: {"at": "x"}}), "untrust"), (records, held({shop: {"wrote": True}}), "show"), (records, held({shop: {"at": "x", "wrote": True, "files": [1]}}), "untrust"), (records, "[]", "set"), (records, "{", "show"), (records, "[" * 200000, "show"),
                                   (self.claude, "[]", "trust"), (self.claude, '{"projects": []}', "trust"), (self.claude, '{"proj', "trust")):
            records.unlink(missing_ok=True)
            self.claude.write_text("{}")
            path.write_text(text)
            with self.subTest(text=text[:80], action=action), self.assertRaises(SystemExit) as c:
                self.run_cmd(action, {"show": None, "set": "full"}.get(action, shop))
            self.assertRegex(c.exception.code, f"^{path} is not .*[.]$")
            self.assertEqual((path.read_text(), records.exists()), (text, path == records))

    def test_null_in_claude_json_counts_as_empty(self):
        for text in ('{"projects": null}', json.dumps({"projects": {str(self.shop): None}})):
            self.claude.write_text(text)
            fc_access.trust(self.shop)
            self.assertIs(self.entry(self.shop), True)
            fc_access.untrust(self.shop)
        self.claude.write_text("[]")
        self.assertIsNone(fc_claude.claude_trusted(self.shop))

    def test_claude_config_dir_moves_the_file_the_trust_is_in_and_an_empty_one_does_not(self):
        work = self.home / "claude-work"; work.mkdir()
        (work / ".claude.json").write_text(json.dumps({"projects": {}}))
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(work)}):
            fc_access.trust(self.shop)
            self.assertIs(fc_claude.claude_trusted(self.shop), True)
        self.assertIsNone(self.entry(self.shop))
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": ""}): self.assertIs(fc_claude.claude_trusted(self.shop), False)
        os.chdir(self.home); self.addCleanup(os.chdir, Path(__file__).parent)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "claude-work"}):
            self.assertEqual((fc_claude.state_file(), fc_host.pane_env()["CLAUDE_CONFIG_DIR"]), (Path.cwd() / "claude-work" / ".claude.json", str(Path.cwd() / "claude-work")))

    def test_untrust_takes_the_trust_back_in_each_file_it_was_written_to_whatever_the_variable_says_then(self):
        work = self.home / "claude-work" / ".claude.json"; work.parent.mkdir()
        work.write_text(json.dumps({"projects": {}}))
        given = lambda: (self.entry(self.shop), json.loads(work.read_text())["projects"].get(str(self.shop), {}).get("hasTrustDialogAccepted"))
        fc_access.trust(self.shop)
        records = json.loads(fc_config.access_file().read_text())
        del records["folders"][str(self.shop)]["files"]  # an older compose's record: it wrote ~/.claude.json
        fc_config.access_file().write_text(json.dumps(records))
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(work.parent)}): fc_access.trust(self.shop)
        self.assertEqual(given(), (True, True))
        fc_access.untrust(self.shop)
        self.assertEqual((given(), self.records()), ((False, False), []))

    def test_trust_reaches_every_claude_account_and_untrust_takes_it_back_even_where_the_account_was_made_after_it(self):
        held = [{"id": f"a{i:016x}", "program": p, "name": None} for i, p in enumerate(("claude", "claude", "codex"))]
        fc_config.access_file().parent.mkdir(parents=True)
        listed = lambda n: fc_accounts.file().write_text(json.dumps({"accounts": held[:n]}))
        files = [fc_accounts.home(x["id"]) / ".claude.json" for x in held]
        given = lambda: [json.loads(f.read_text())["projects"].get(str(self.shop), {}).get("hasTrustDialogAccepted") for f in (self.claude, *files[:2])]
        for x in held: fc_accounts.prepare(x["program"], fc_accounts.home(x["id"]))
        listed(3)
        with mock.patch.object(fc_claude, "keep_trust", side_effect=lambda *a, real=fc_claude.keep_trust, **k: k["file"] != files[1] and real(*a, **k)), \
                self.assertRaisesRegex(ValueError, "were busy"): fc_access.trust(self.shop)
        self.assertEqual((given(), self.records()), ([False, False, None], []))  # one that fails takes the others back
        fc_access.trust(self.shop)
        self.assertEqual((given(), json.loads(fc_config.access_file().read_text())["folders"][str(self.shop)]["files"], files[2].exists()), ([True] * 3, [str(self.claude), *map(str, files[:2])], False))
        fc_access.untrust(self.shop)
        self.assertEqual(given(), [False] * 3)
        listed(1); files[1].unlink()
        fc_access.trust(self.shop)
        fc_accounts.prepare("claude", files[1].parent); listed(2)
        self.assertEqual(given(), [True] * 3)
        fc_access.untrust(self.shop)
        self.assertEqual(given(), [False] * 3)

    def test_a_damaged_accounts_record_is_named_after_the_recorded_files_are_taken_back(self):
        fc_access.trust(self.shop)
        fc_accounts.file().write_text("{")
        with self.assertRaisesRegex(ValueError, "no longer trusted in .*claude.json.*accounts.json is not what compose wrote"): fc_access.untrust(self.shop)
        self.assertEqual((self.entry(self.shop), self.records()), (False, [str(self.shop)]))  # the record stays: an account may still hold the trust
        fc_accounts.file().unlink()
        fc_access.untrust(self.shop)
        self.assertEqual(self.records(), [])

    @unittest.skipUnless(sys.platform == "darwin", "a Mac's disk finds a name typed in any case")
    def test_a_folder_typed_in_the_wrong_case_is_recorded_as_the_disk_spells_it(self):
        fc_access.trust(self.home / "SHOP")
        self.assertEqual((self.records(), self.entry(self.shop)), ([str(self.shop)], True))

    def test_trust_is_taken_back_when_compose_cannot_record_it_and_no_name_is_no_folder(self):
        with mock.patch.object(fc_access, "_save", side_effect=OSError("disk full")), self.assertRaisesRegex(OSError, "disk full"):
            fc_access.trust(self.shop)
        self.assertIs(self.entry(self.shop), False)
        with mock.patch.object(fc_access, "_save", side_effect=OSError("disk full")), mock.patch.object(fc_claude, "keep_trust", side_effect=[True, False]), \
                self.assertRaisesRegex(ValueError, "disk full.*still trusted in .*claude.json"):
            fc_access.trust(self.shop)
        os.chdir(self.shop); self.addCleanup(os.chdir, Path(__file__).parent)
        with self.assertRaisesRegex(ValueError, "Name a folder"): fc_access.trust("")


if __name__ == "__main__":
    unittest.main()
