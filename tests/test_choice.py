import hermetic  # first: no test sees the real home
import importlib.machinery, importlib.util, io, json, os, shutil, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
os.environ["HERDR_ENV"] = ""
_spec = importlib.util.spec_from_loader("fc", importlib.machinery.SourceFileLoader("fc", str(Path(__file__).resolve().parents[1] / "bin" / "compose.py")))
fc = importlib.util.module_from_spec(_spec)
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
_spec.loader.exec_module(fc)
import fc_accounts, fc_browser, fc_choice, fc_claude, fc_config, fc_core, fc_hooks, fc_links, fc_machines, fc_turnhost

WORK, OTHER, CODEX = "a" + "1" * 16, "a" + "2" * 16, "a" + "3" * 16
HERE = {"HERDR_ENV": "1", "HERDR_SOCKET_PATH": "/s", "HERDR_PANE_ID": "w1:p1"}


class Choice(unittest.TestCase):
    def setUp(self):
        for k in ("CLAUDECODE", "COMPOSE_HARNESS", "COMPOSE_ROLE", "CODEX_THREAD_ID", "GROK_SESSION_ID", "PI_CODING_AGENT", "COMPOSE_MANAGER_ID", "CLAUDE_CODE_SESSION_ID",  # the suite run by an agent is not one here
                  *fc_accounts.PROGRAMS.values(), *(v for names in fc_accounts.SIGN_IN_VARS.values() for v in names)): os.environ.pop(k, None)
        fc_accounts.file().parent.mkdir(parents=True)
        fc_accounts.file().write_text(json.dumps({"accounts": [{"id": i, "program": p, "name": n} for i, p, n in ((WORK, "claude", "Work"), (OTHER, "claude", None), (CODEX, "codex", None))]}))
        self.home = Path(os.environ["HOME"])
        self.addCleanup(shutil.rmtree, fc_config.CONFIG_PATH.parent / "account-told", ignore_errors=True)  # beside the config, whose path is the file's and not the test's
        shell = self.home / "shell"  # the person's: it reads its startup file, then runs what `-c` gives it
        shell.write_text('#!/bin/sh\ntouch "$HOME/asked"\n[ -f "$HOME/profile" ] && . "$HOME/profile"\neval "$4"\n'); shell.chmod(0o755)
        os.environ["SHELL"] = str(shell)
        self.asked, self.problem = [], None  # what each machine was asked, and what it answers
        def problem(host, models, workspace): self.asked.append((host, models, workspace)); return self.problem and f"{host} cannot build: {self.problem}."
        tailnet = {"Self": {"DNSName": "here.t.ts.net."}, "Peer": {n: {"DNSName": f"{n}.t.ts.net."} for n in ("air", "box", "mini")}}
        for p in (mock.patch.object(fc_turnhost, "problem", problem), mock.patch.object(fc_browser, "tailscale_status", return_value=tailnet)): p.start(); self.addCleanup(p.stop)
        self.proj = Path(tempfile.mkdtemp()) / "shop"; (self.proj / "results" / "crew").mkdir(parents=True)

    def run_cmd(self, *args):
        with mock.patch.object(sys, "argv", ["compose", *args]), mock.patch("sys.stdout", io.StringIO()) as out: fc.main()
        return out.getvalue()

    def refused(self, *args):
        with self.assertRaises(SystemExit) as c: self.run_cmd(*args)
        return str(c.exception.code)

    def new(self, *args): return json.loads(self.run_cmd("manager", "new", *args))

    def test_new_prints_the_id_and_exactly_the_environment_of_the_managers_terminal(self):
        made = self.new("--account", f"claude={WORK}", "--machine", "here", "--machine", "air")
        self.assertRegex(made["id"], r"^m[0-9a-f]{16}$")
        self.assertEqual(made["env"], {"COMPOSE_MANAGER_ID": made["id"], "CLAUDE_CONFIG_DIR": str(fc_accounts.home(WORK))})
        self.assertEqual(json.loads(self.run_cmd("manager", "show", made["id"], "--json")), {**made, "choice": {"accounts": {"claude": {"id": WORK, "name": "Work"}}, "machines": ["here", "air"]}})
        plain = self.new()
        self.assertEqual(plain["env"], {"COMPOSE_MANAGER_ID": plain["id"]})
        self.assertIsNone(fc_choice.choice(plain["id"]))

    def test_set_changes_only_what_it_names(self):
        m = self.new("--account", f"claude={WORK}", "--machine", "air")["id"]
        self.run_cmd("manager", "set", m, "--account", f"codex={CODEX}")
        self.assertEqual(fc_choice.read(m), {"accounts": {"claude": WORK, "codex": CODEX}, "machines": ["air"]})
        self.run_cmd("manager", "set", m, "--account", "claude=default", "--machine", "here", "--machine", "air")
        self.assertEqual(fc_choice.read(m), {"accounts": {"codex": CODEX}, "machines": ["here", "air"]})
        self.run_cmd("manager", "set", m, "--account", "codex=default", "--machine", "here")  # this Mac alone is no list
        self.assertEqual((fc_choice.read(m), fc_choice.choice(m)), ({"accounts": {}, "machines": None}, None))

    def test_what_cannot_be_chosen_is_refused_and_changes_nothing(self):
        m = self.new("--account", f"claude={WORK}")["id"]
        before = fc_choice.file().read_text()
        for bad in (("--account", f"codex={WORK}"), ("--account", "claude=a" + "9" * 16), ("--account", "pi=default"), ("--account", "claude"), ("--machine", ""), ("--machine", "-oProxyCommand=x"), ("--machine", "two words")):
            for verb in (("new",), ("set", m)):
                with self.subTest(verb=verb[0], bad=bad): self.assertTrue(self.refused("manager", *verb, *bad))
        for args in (("set", m), ("set", "m" + "0" * 16, "--machine", "here"), ("set", m, "--any-machine"), ("new", m), ("show",)): self.assertTrue(self.refused("manager", *args), args)
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            for args in (("new",), ("set", m, "--machine", "here")): self.assertTrue(self.refused("manager", *args).startswith("This is the person's to decide"))
        self.assertEqual(fc_choice.file().read_text(), before)

    def config(self, **cfg):
        path = fc_config.CONFIG_PATH; path.parent.mkdir(parents=True, exist_ok=True); self.addCleanup(path.unlink, missing_ok=True)
        path.write_text(cfg.pop("text", None) or json.dumps(cfg))

    def test_a_machine_that_is_not_ready_is_refused_with_the_reason_and_only_the_ones_just_named_are_asked(self):
        self.config(models={"implementer": "pi:x/one", "fallback": "codex"})
        m = self.new("--machine", "here", "--machine", "air")["id"]
        self.assertEqual(self.asked, [("air", ["codex", "pi:x/one"], "default")])
        self.asked.clear(); self.run_cmd("manager", "set", m, "--account", f"codex={CODEX}"); self.assertEqual(self.asked, [])
        before, self.problem = fc_choice.file().read_text(), "Codex is not signed in there"
        self.assertEqual(self.refused("manager", "new", "--machine", "air"), "air cannot build: Codex is not signed in there.")
        self.assertEqual(self.refused("manager", "set", m, "--machine", "box"), "box cannot build: Codex is not signed in there.")
        self.assertEqual(self.asked[-1], ("box", ["pi:x/one"], "default"))  # Codex has a chosen account now, so its work stays on this Mac
        self.assertEqual(fc_choice.file().read_text(), before)
        self.asked.clear(); self.config(text="{"); self.run_cmd("manager", "set", m, "--machine", "here"); self.run_cmd("manager", "show", m)  # neither needs the config
        self.assertEqual(self.asked, []); self.assertTrue(self.refused("manager", "new", "--machine", "air"))

    def test_a_name_of_a_machine_becomes_the_host_the_config_names_and_the_choice_reads_as_the_ids_of_fleet(self):
        self.config(browser_host="me@air")
        with mock.patch.object(fc_machines, "other", lambda m: {"id": m[1]}), mock.patch.object(fc_machines, "this_mac", lambda: {"id": "here"}), \
                mock.patch.object(fc_machines, "machine_of", lambda host, status: fc_machines.tailnet_entry(host, status)):
            ids = lambda: [m["id"] for m in fc_machines.machines()["machines"]]
            for named, hosts, shown in ((("air",), ["me@air"], ["air"]), (("air.t.ts.net", "AIR", "here.t.ts.net"), ["me@air", "here"], ["air", "here"]), (("you@air.t.ts.net",), ["you@air.t.ts.net"], ["air"]),
                                        (("me@box",), ["me@box"], ["box"]), (("box",), ["me@box"], ["box"]), (("mini.t.ts.net",), ["mini.t.ts.net"], ["mini.t.ts.net"]), (("mini",), ["mini.t.ts.net"], ["mini.t.ts.net"])):
                with self.subTest(named):
                    m = self.new(*(w for n in named for w in ("--machine", n)))["id"]
                    self.assertEqual((fc_choice.read(m)["machines"], fc_choice.choice(m)["machines"]), (hosts, shown))
                    self.assertLessEqual(set(shown), set(ids()))
            self.config(browser_host="mini")  # the id the app knows a machine by does not change with the config
            self.assertEqual(ids(), ["here", "mini.t.ts.net", "air", "box"])

    def test_apply_sets_a_chosen_accounts_folder_and_takes_out_only_the_tokens_nothing_else_reads(self):
        m = self.new("--account", f"claude={WORK}")["id"]
        keys = [v for names in fc_accounts.SIGN_IN_VARS.values() for v in names]
        os.environ.update(dict.fromkeys(keys, "x"), COMPOSE_MANAGER_ID=m)
        fc_choice.apply()
        self.assertEqual(os.environ["CLAUDE_CONFIG_DIR"], str(fc_accounts.home(WORK)))
        self.assertEqual({k for k in keys if k not in os.environ}, {"CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_SECURESTORAGE_CONFIG_DIR"})  # Codex has no chosen account, pi reads the API keys
        self.assertEqual(fc_accounts.blanks("claude"), dict.fromkeys(("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"), ""))  # the program itself gets none
        del os.environ["ANTHROPIC_API_KEY"]
        self.assertNotIn("ANTHROPIC_API_KEY", fc_accounts.blanks("claude"))
        self.assertEqual(fc_accounts.blanks("codex"), {})
        os.environ["ANTHROPIC_AUTH_TOKEN"] = ""  # emptied for a team lead: its own teammates get it emptied too, and what is not Claude Code does not see it
        self.assertIn("ANTHROPIC_AUTH_TOKEN", fc_accounts.blanks("claude")); self.assertNotIn("ANTHROPIC_AUTH_TOKEN", fc_core.clean_env())

    def test_apply_on_default_takes_out_an_accounts_folder_and_leaves_the_persons_own(self):
        m = self.new()["id"]
        for manager in (m, "m" + "0" * 16, "../../x"):  # one with no choice, one that is in no record, one that is no id
            os.environ.update(COMPOSE_MANAGER_ID=manager, CLAUDE_CONFIG_DIR=str(fc_accounts.home(WORK)), CODEX_HOME="/me/codex")
            fc_choice.apply()
            self.assertEqual((os.environ.get("CLAUDE_CONFIG_DIR"), os.environ["CODEX_HOME"]), (None, "/me/codex"), manager)

    def test_without_an_id_nothing_changes_and_no_file_is_made(self):
        before, files = dict(os.environ), sorted(fc_accounts.file().parent.iterdir())
        fc_choice.apply(); fc_choice.apply(self.proj)
        self.assertEqual((dict(os.environ), sorted(fc_accounts.file().parent.iterdir())), (before, files))

    def test_a_terminal_that_lost_its_environment_finds_the_id_only_when_the_project_names_it(self):
        m = self.new("--account", f"claude={WORK}")["id"]
        (self.proj / "results" / "manager.json").write_text(json.dumps({"session": "w1:p1", "herdr": "work", "id": m}))
        (self.proj / "results" / "crew" / "shop-tests.json").write_text(json.dumps({"name": "shop-tests", "role": "tests", "pane": "w1:p2"}))
        (self.proj / "results" / "crew" / "shop-old.json").write_text(json.dumps({"name": "shop-old", "role": "old", "pane": "w1:p3", "closed": {"at": "", "why": ""}}))
        for pane, session, found in (("w1:p1", "work", m), ("w1:p1", "another", None), ("w1:p2", "work", m), ("w1:p2", "another", None), ("w1:p3", "work", None), ("w1:p4", "work", None)):
            with self.subTest(pane=pane, session=session), mock.patch.dict(os.environ, {**HERE, "HERDR_PANE_ID": pane, "HERDR_SESSION": session}):
                fc_choice.apply(self.proj)
                self.assertEqual((os.environ.get("COMPOSE_MANAGER_ID"), "CLAUDE_CONFIG_DIR" in os.environ), (found, bool(found)))

    def test_a_new_session_in_a_pane_whose_number_was_given_out_again_is_not_the_old_manager(self):
        m = self.new("--account", f"claude={WORK}")["id"]
        held = {"session": "w1:p1", "id": m, "conversation": {"agent": "claude", "value": "old"}}
        for record, mine, found in ((held, {"CLAUDE_CODE_SESSION_ID": "new"}, None), (held, {"CODEX_THREAD_ID": "new"}, None), (held, {"CLAUDE_CODE_SESSION_ID": "old"}, m), (held, {}, m),
                                    ({**held, "conversation": None}, {"CLAUDE_CODE_SESSION_ID": "new"}, m)):
            (self.proj / "results" / "manager.json").write_text(json.dumps(record))
            with self.subTest(record=record, mine=mine), mock.patch.dict(os.environ, {**HERE, **mine}):
                fc_choice.apply(self.proj)
                self.assertEqual(os.environ.get("COMPOSE_MANAGER_ID"), found)

    def prompted(self, session="s1", folder=".claude/projects", **env):
        """What the agent of a session is told with a prompt; the hook is a process of its own, started with `env`."""
        said = {"hook_event_name": "UserPromptSubmit", "session_id": session, "prompt": "go", "cwd": ".", "transcript_path": str(self.home / folder / "x" / f"{session}.jsonl")}
        with mock.patch.dict(os.environ, {**HERE, "HERDR_SESSION": "work", **env}), mock.patch.object(sys, "stdin", io.StringIO(json.dumps(said))), \
                mock.patch.object(fc_core, "all_projects", return_value={p.name: (p, p) for p in (self.proj.with_name("web"), self.proj)}) as self.listed:
            out = self.run_cmd("skillcheck")
        return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""

    def test_an_agent_that_runs_on_another_account_than_the_chosen_one_is_told_once(self):
        m = self.new("--account", f"claude={WORK}", "--account", f"codex={CODEX}")["id"]
        for account in (WORK, OTHER): fc_accounts.prepare("claude", fc_accounts.home(account))
        fc_accounts.prepare("codex", fc_accounts.home(CODEX))
        on = lambda account: {"COMPOSE_MANAGER_ID": m, "CLAUDE_CONFIG_DIR": str(fc_accounts.home(account))}
        self.assertEqual((self.prompted(), self.listed.call_count, self.prompted(**on(WORK))), ("", 1, ""))  # no manager of its own, and git asked once; the chosen account
        self.assertEqual(list(fc_config.CONFIG_PATH.parent.glob("account-told/*")), [])
        said = self.prompted(**on(OTHER))  # the choice changed while it runs
        self.assertRegex(said, f"Claude Code in this session runs on the account {OTHER}, but the account Work is chosen.*started again")
        self.assertEqual((self.prompted(**on(OTHER)), self.prompted(**on(WORK))), ("", ""))
        (self.proj / "results" / "manager.json").write_text(json.dumps({"session": "w1:p1", "herdr": "work", "id": m, "conversation": {"agent": "claude", "value": "s1"}}))
        self.assertRegex(self.prompted(), "runs on its own sign-in, but the account Work")  # the same session, restored after a restart of the Mac
        self.assertEqual((self.prompted(), self.prompted("s2"), self.prompted("s3", COMPOSE_ACCOUNT_LOOKED="1", **on(OTHER))), ("", "", ""))  # told; another session in the pane; started by a compose that looked
        self.assertRegex(self.prompted("s4", ".codex/sessions", COMPOSE_MANAGER_ID=m), f"Codex in this session runs on its own sign-in, but the account {CODEX}")

    def test_a_teammate_restored_after_a_takeover_from_another_terminal_session_is_told_too(self):
        m = self.new("--account", f"claude={WORK}")["id"]
        proj = self.proj.parent / ".compose" / "shop"; proj.parent.mkdir(); self.proj = self.proj.rename(proj)
        (proj / "results" / "manager.json").write_text(json.dumps({"session": "w1:p9", "herdr": "another", "id": m}))
        (proj / "results" / "crew" / "shop-tests.json").write_text(json.dumps({"name": "shop-tests", "role": "tests", "pane": "w1:p2"}))
        self.assertRegex(self.prompted(HERDR_PANE_ID="w1:p2"), "its own sign-in, but the account Work")
        self.assertEqual(self.prompted("s2", HERDR_PANE_ID="w1:p3"), "")
        (proj / "results" / "manager.json").write_text(json.dumps({"session": "w1:p9"}))  # taken over by a manager with no choice
        self.assertRegex(self.prompted("s3", COMPOSE_ROLE="crew", COMPOSE_REPO=str(proj.parents[1]), COMPOSE_PROJECT="shop", COMPOSE_MANAGER_ID=m, CLAUDE_CONFIG_DIR=str(fc_accounts.home(WORK))),
                         "runs on the account Work, but its own sign-in is chosen")

    def test_a_command_says_it_on_stderr_and_a_damaged_record_stops_no_hook(self):
        m = self.new("--account", f"claude={WORK}")["id"]
        def said(**env):
            with mock.patch.dict(os.environ, {"COMPOSE_MANAGER_ID": m, "CLAUDE_CODE_SESSION_ID": "s1", **env}), mock.patch("sys.stderr", io.StringIO()) as err, \
                    mock.patch.object(fc_core, "all_projects", return_value={}): self.refused("projects")
            return err.getvalue()
        self.assertRegex(said(), "Claude Code in this session runs on its own sign-in, but the account Work")
        self.assertEqual((said(), said(CLAUDE_CODE_SESSION_ID="s2", CODEX_THREAD_ID="t"), self.prompted(COMPOSE_MANAGER_ID=m)), ("", "", ""))  # once; which of two programs runs here is not known; the hook of the same session
        fc_choice.file().write_text("{")
        self.assertEqual(self.prompted("s3", COMPOSE_MANAGER_ID=m), "")

    def test_what_was_told_is_kept_through_no_link_and_where_it_cannot_be_kept_only_the_hook_says_it(self):
        m = self.new("--account", f"claude={WORK}")["id"]
        right, wrong = ({"COMPOSE_MANAGER_ID": m, "CLAUDE_CONFIG_DIR": str(fc_accounts.home(i))} for i in (WORK, OTHER))
        told, theirs = fc_config.CONFIG_PATH.parent / "account-told", self.home / "theirs"
        told.mkdir(parents=True); theirs.write_text("mine"); (told / "s1").symlink_to(theirs)
        self.assertIn("the account Work is chosen", self.prompted(**wrong))
        self.assertEqual((theirs.read_text(), (told / "s1").is_symlink()), ("mine", False))
        told.chmod(0o500); self.addCleanup(told.chmod, 0o700)
        self.assertEqual(self.prompted(**right), "")  # the file of before cannot go
        self.assertTrue(all(self.prompted("s2", **wrong) for _ in range(2)))
        with mock.patch.dict(os.environ, {**wrong, "CLAUDE_CODE_SESSION_ID": "s2"}), mock.patch("sys.stderr", io.StringIO()) as err: fc_choice.begin(); fc_choice.tell()
        self.assertEqual(err.getvalue(), "")
        told.chmod(0o700); shutil.rmtree(told); (self.home / "elsewhere").mkdir(); told.symlink_to(self.home / "elsewhere")
        self.assertTrue(self.prompted("s3", **wrong))
        self.assertEqual(list((self.home / "elsewhere").iterdir()), [])
        told.unlink(); told.mkdir()

    def test_a_teammate_uses_the_manager_that_holds_its_project_now(self):
        first, second = (self.new("--account", f"claude={i}")["id"] for i in (WORK, OTHER))
        repo = self.proj.parent; (repo / ".compose").mkdir(); proj = self.proj.rename(repo / ".compose" / "shop")
        mate = {"COMPOSE_ROLE": "orchestrator", "COMPOSE_REPO": str(repo), "COMPOSE_PROJECT": "shop"}
        for record, inherited, manager, account in (({"id": second}, first, second, OTHER), ({"session": "w1:p9"}, first, None, None), ({"id": second}, None, second, OTHER), (None, first, first, WORK)):
            with self.subTest(record=record, inherited=inherited), mock.patch.dict(os.environ, mate):
                (proj / "results" / "manager.json").unlink(missing_ok=True)
                if record: (proj / "results" / "manager.json").write_text(json.dumps(record))
                if inherited: os.environ.update(COMPOSE_MANAGER_ID=inherited, CLAUDE_CONFIG_DIR=str(fc_accounts.home(WORK)))
                fc_choice.apply()
                self.assertEqual((os.environ.get("COMPOSE_MANAGER_ID"), os.environ.get("CLAUDE_CONFIG_DIR")), (manager, account and str(fc_accounts.home(account))))

    def test_a_shell_whose_startup_files_undo_the_choice_is_refused_by_name_and_never_by_value(self):
        for line, name in (("export CLAUDE_CODE_OAUTH_TOKEN=sEcret", "CLAUDE_CODE_OAUTH_TOKEN"), ("export CLAUDE_CONFIG_DIR=/sEcret", "CLAUDE_CONFIG_DIR"), ("ANTHROPIC_API_KEY=sEcret; echo $ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY")):
            (self.home / "profile").write_text(line + "\n")
            with self.subTest(name), mock.patch("sys.stderr", io.StringIO()) as err:
                said = self.refused("manager", "new", "--account", f"claude={WORK}")
                self.assertIn(f"startup files set {name},", said); self.assertNotIn("sEcret", said + err.getvalue())
                with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(fc_accounts.home(WORK))}), self.assertRaises(SystemExit) as c: fc_links.ready_account("claude")
                self.assertIn(name, str(c.exception.code))
        self.assertFalse(fc_choice.file().exists())
        (self.home / "profile").write_text("export CODEX_API_KEY=sEcret OPENAI_API_KEY=sEcret\n")
        self.assertIn("startup files set CODEX_API_KEY,", self.refused("manager", "new", "--account", f"codex={CODEX}"))
        (self.home / "profile").write_text("export OPENAI_API_KEY=sEcret\n")
        self.new("--account", f"codex={CODEX}")  # Codex's own turns do not read that one
        (self.home / "asked").unlink()
        m = self.new("--machine", "air")["id"]; self.run_cmd("manager", "set", m, "--account", "claude=default"); fc_links.ready_account("claude"); fc_links.ready_account(None)
        self.assertFalse((self.home / "asked").exists())  # no chosen account, no shell
        with mock.patch.object(fc_choice.fc_limits, "talk", return_value=None), mock.patch("sys.stderr", io.StringIO()) as err: self.new("--account", f"claude={WORK}")
        self.assertIn("did not answer", err.getvalue())

    def test_a_command_that_names_no_project_finds_the_manager_over_all_of_them(self):
        m = self.new()["id"]
        other = self.proj.with_name("web"); (other / "results").mkdir(parents=True)
        (self.proj / "results" / "manager.json").write_text(json.dumps({"session": "w1:p1", "id": m}))
        with mock.patch.object(fc_core, "all_projects", return_value={p.name: (p, p) for p in (other, self.proj)}):
            for project, found in ((None, m), ("web", None), ("new", m)):
                with self.subTest(project=project), mock.patch.dict(os.environ, HERE):
                    fc_hooks.restore_command_env(SimpleNamespace(repo=str(other), project=project))
                    self.assertEqual(os.environ.get("COMPOSE_MANAGER_ID"), found)

    def test_a_damaged_record_stops_a_command_and_never_a_hook_or_the_fleet_report(self):
        m = self.new("--account", f"claude={WORK}")["id"]
        os.environ["COMPOSE_MANAGER_ID"] = m
        (self.proj / "results" / "manager.json").write_text(json.dumps({"session": "w1:p1", "id": m}))
        fleet = lambda: json.loads(self.run_cmd("fleet", "--json", "--state", "--repo", str(self.proj)))
        for text in ("{", "[]", json.dumps({"managers": {m: {"accounts": {"claude": "../x"}}}}), json.dumps({"managers": {m: {"accounts": {}, "machines": []}}}), json.dumps({"managers": {m: {"accounts": {}, "machines": ["air"], "ids": {"air": "-x"}}}})):
            fc_choice.file().write_text(text)
            with self.subTest(text):
                self.assertIn("managers.json is not what compose wrote", self.refused("projects"))
                with mock.patch.object(sys, "stdin", io.StringIO("{}")): self.assertEqual(self.run_cmd("guard"), "")
                self.assertEqual(fleet(), {"projects": [], "left_out": []})
                with mock.patch.dict(os.environ, HERE), mock.patch.object(fc_core, "all_projects", return_value={"shop": (self.proj, self.proj)}):  # a terminal that lost its environment
                    del os.environ["COMPOSE_MANAGER_ID"]
                    fc_hooks.restore_pane_env(".")
                    self.assertNotIn("COMPOSE_MANAGER_ID", os.environ)
                    self.assertEqual(fleet(), {"projects": [], "left_out": []})
                    with self.assertRaises(SystemExit): fc_hooks.restore_command_env(SimpleNamespace(repo=str(self.proj), project="shop"))
                self.assertIn("managers.json is not", self.refused("account", "remove", WORK))
                self.assertEqual((fc_choice.file().read_text(), len(fc_accounts.accounts())), (text, 3))

    def test_the_configs_own_environment_never_outranks_the_choice(self):
        os.environ["COMPOSE_MANAGER_ID"] = self.new("--account", f"claude={WORK}")["id"]
        config = Path(os.environ["COMPOSE_CONFIG"]); config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"env": {"CLAUDE_CONFIG_DIR": "/other", "CLAUDE_CODE_OAUTH_TOKEN": "x"}}))
        with mock.patch.object(fc.fc_config, "CONFIG_PATH", config), mock.patch.object(fc.fc_core, "all_projects", return_value={}): self.assertIn("no compose projects", self.refused("projects"))
        self.assertEqual((os.environ["CLAUDE_CONFIG_DIR"], "CLAUDE_CODE_OAUTH_TOKEN" in os.environ), (str(fc_accounts.home(WORK)), False))

    def test_removing_an_account_puts_its_managers_on_default_first_and_names_them(self):
        used, other = self.new("--account", f"claude={WORK}", "--account", f"codex={CODEX}", "--machine", "air")["id"], self.new("--account", f"claude={OTHER}")["id"]
        seen, remove = [], fc_accounts.remove
        def gone(account):
            seen.append(fc_choice.read(used)["accounts"])
            if len(seen) == 1: raise OSError("disk full")
            remove(account)
        with mock.patch.object(fc_accounts, "remove", gone), mock.patch.object(fc_accounts, "_sign_out"):
            self.assertEqual(self.refused("account", "remove", WORK), "disk full")
            self.assertEqual(fc_choice.read(used)["accounts"], {"claude": WORK, "codex": CODEX})  # the account is still there, and so is the choice
            said = self.run_cmd("account", "remove", WORK)
        self.assertEqual(seen, [{"codex": CODEX}] * 2)
        self.assertEqual((fc_choice.read(used), fc_choice.read(other)["accounts"]), ({"accounts": {"codex": CODEX}, "machines": ["air"]}, {"claude": OTHER}))
        self.assertIn(used, said); self.assertNotIn(other, said)

    def test_a_teammate_on_an_added_account_may_write_its_memory_but_no_record_or_sign_in(self):
        folder = "~/" + str(fc_accounts.file().parent.relative_to(Path.home()))
        self.assertEqual(fc_claude.record_rules(), [f"Edit({folder}/**)"])
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(fc_accounts.home(WORK))}): self.assertEqual(fc_claude.record_rules(), [f"Edit({folder}/*.*)", f"Edit({folder}/accounts/*/*.*)"])

    def test_a_hook_knows_its_program_after_the_managers_account_changed(self):
        """The session still runs on the account it was started with, so its transcript is spelled under that one's folder."""
        for account in (CODEX, "a" + "4" * 16): fc_accounts.prepare("codex", fc_accounts.home(account))
        os.environ["CODEX_HOME"] = str(fc_accounts.home(CODEX))
        said = json.dumps({"transcript_path": str(fc_accounts.home("a" + "4" * 16) / "sessions" / "x.jsonl")})
        with mock.patch.object(sys, "stdin", io.StringIO(said)): self.assertEqual(fc_hooks.hook_program().get("name"), "Codex")


if __name__ == "__main__":
    unittest.main()
