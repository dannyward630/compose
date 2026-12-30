import hermetic  # first: no test sees the real home
import importlib.machinery, importlib.util, io, json, os, signal, sys, unittest
from pathlib import Path
from unittest import mock
# tests/test_modules.py fails a test file without the next line
os.environ["HERDR_ENV"] = ""
_spec = importlib.util.spec_from_loader("fc", importlib.machinery.SourceFileLoader("fc", str(Path(__file__).resolve().parents[1] / "bin" / "compose.py")))
fc = importlib.util.module_from_spec(_spec)
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
_spec.loader.exec_module(fc)
import fc_proc, fc_accounts, fc_checks, fc_config, fc_core, fc_links, fc_mcp

SIGN_IN_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "XAI_API_KEY", "CLAUDE_SECURESTORAGE_CONFIG_DIR")


class Accounts(unittest.TestCase):
    def setUp(self):
        for k in ("CLAUDECODE", "COMPOSE_HARNESS", "COMPOSE_ROLE", "CODEX_THREAD_ID", "GROK_SESSION_ID", "PI_CODING_AGENT"):  # the suite run by an agent is not one here
            os.environ.pop(k, None)
        self.home = Path(os.environ["HOME"])
        self.records = fc_config.access_file().with_name("accounts.json")
        self.programs = self.home / "programs"; self.programs.mkdir()
        os.environ["PATH"] = f"{self.programs}{os.pathsep}{os.environ['PATH']}"
        for exe in ("claude", "codex", "grok"): self.stand_in(exe)

    def stand_in(self, exe, code=0):
        """A program that writes down its arguments, its folder and which sign-in variables it was given, signs in to its folder, which must be there, and exits with `code`."""
        path = self.programs / exe
        path.write_text(f'#!/bin/sh\n{{ echo "$@"; echo "${fc_accounts.PROGRAMS[exe]}"; for v in {" ".join(SIGN_IN_VARS)}; do eval "[ -n \\"\\${{$v+x}}\\" ]" && echo "$v"; done; }} > "{self.home}/ran"\n'
                        f'echo signed > "${fc_accounts.PROGRAMS[exe]}/token" || exit 9\nexit {code}\n')
        path.chmod(0o755)

    def run_cmd(self, *args):
        """What `compose account <args>` prints."""
        with mock.patch.object(sys, "argv", ["compose", "account", *args]), mock.patch("sys.stdout", io.StringIO()) as out: fc.main()
        return out.getvalue()

    def refused(self, *args):
        with self.assertRaises(SystemExit) as c: self.run_cmd(*args)
        return str(c.exception.code)

    def test_a_new_account_is_signed_in_with_the_programs_own_command_in_a_private_folder(self):
        os.environ.update(dict.fromkeys(SIGN_IN_VARS, "x"))
        for program, command in (("claude", "auth login"), ("codex", "login"), ("grok", "login")):
            with self.subTest(program):
                self.run_cmd("add", program, "--name", "Work")
                made = fc_accounts.accounts()[-1]
                home = fc_accounts.home(made["id"])
                self.assertRegex(made["id"], r"^a[0-9a-f]{16}$")
                self.assertEqual((made["program"], made["name"], home.parent, home.stat().st_mode & 0o777), (program, "Work", fc_accounts.root(), 0o700))
                self.assertEqual((self.home / "ran").read_text().splitlines(), [command, str(home)])  # and none of the variables

    def test_what_the_person_set_up_is_shared_and_what_signs_in_is_not(self):
        own, home = self.home / ".claude", self.home / "account"
        (own / "skills").mkdir(parents=True, exist_ok=True)
        for name in ("settings.json", ".credentials.json"): (own / name).write_text("{}")
        (self.home / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True, "theme": "dark", "oauthAccount": {"emailAddress": "me"}, "userID": "u",
                                                            "projects": {"/shop": {"hasTrustDialogAccepted": True, "lastCost": 1}, "/web": {"hasTrustDialogAccepted": False}}}))
        fc_accounts.prepare("claude", home)
        self.assertEqual({p.name: p.resolve() for p in home.iterdir() if p.is_symlink()}, {n: (own / n).resolve() for n in ("projects", "skills", "settings.json")})
        self.assertEqual(json.loads((home / ".claude.json").read_text()), {"hasCompletedOnboarding": True, "theme": "dark", "projects": {"/shop": {"hasTrustDialogAccepted": True}}})
        self.assertFalse((home / ".credentials.json").exists())
        fc_accounts.prepare("codex", self.home / "other")
        self.assertEqual([p.name for p in (self.home / "other").iterdir()], ["sessions"])
        self.assertEqual([(self.home / p).stat().st_mode & 0o777 for p in (".claude/projects", ".codex/sessions")], [0o700] * 2)  # conversations, made here when missing

    def test_a_claude_account_gets_composes_own_framelink_entry_and_nothing_else_of_the_persons_servers(self):
        person, home = self.home / ".claude.json", self.home / "account"
        own = {"type": "stdio", "command": "npx", "args": ["-y", "figma-developer-mcp", "--stdio", "--env", str(fc_mcp.FRAMELINK_ENV), "--no-telemetry"], "env": {}}
        def servers(entry):
            person.write_text(json.dumps({"mcpServers": {"framelink-figma": entry, "mine": {"command": "x", "env": {"KEY": "sEcret"}}}}))
            fc_accounts.prepare("claude", home)
            return json.loads((home / ".claude.json").read_text()).get("mcpServers")
        for more in ({"env": {"FIGMA_API_KEY": "sEcret"}}, {"args": [*own["args"], "--figma-api-key=sEcret"]}, {"args": [*own["args"][:4], "/other/.env", "--no-telemetry"]}, {"command": "sh"}, {"type": "http"}, {"headers": {"X": "sEcret"}}):
            with self.subTest(more): self.assertIsNone(servers({**own, **more}))
        for other in ("x", None, []): self.assertIsNone(servers(other))
        (home / ".claude.json").write_text(json.dumps({"oauthAccount": 1, "mcpServers": {"its-own": {"command": "y"}, "framelink-figma": {"command": "older"}}}))
        self.assertEqual(servers(own), {"its-own": {"command": "y"}, "framelink-figma": own})
        self.assertEqual(json.loads((home / ".claude.json").read_text())["oauthAccount"], 1)

    def test_a_framelink_added_later_reaches_an_account_before_a_teammate_starts_there(self):
        self.run_cmd("add", "claude")
        home = fc_accounts.home(fc_accounts.accounts()[0]["id"])
        (self.home / ".claude.json").write_text(json.dumps({"mcpServers": {"framelink-figma": {"command": "npx", "args": list(fc_mcp.FRAMELINK_COMMAND[1:])}}}))
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}), mock.patch.object(fc_links.fc_choice, "check_shell"): fc_links.ready_account("claude")
        self.assertIn("framelink-figma", json.loads((home / ".claude.json").read_text())["mcpServers"])

    def test_prepare_repairs_links_and_leaves_what_the_account_holds_itself(self):
        own, home = self.home / ".claude", self.home / "account"
        for name in ("projects", "skills", "plans", "tasks"): (own / name).mkdir(parents=True, exist_ok=True)
        for name in ("projects", "tasks"): (home / name).mkdir(parents=True)
        (home / "projects" / "a.jsonl").write_text("kept"); (home / ".claude.json").write_text('{"oauthAccount": 1}'); (home / "skills").symlink_to(self.home / "gone")
        fc_accounts.prepare("claude", home)
        fc_accounts.prepare("claude", home)
        self.assertEqual(((home / "projects").is_symlink(), (home / "projects" / "a.jsonl").read_text(), (home / ".claude.json").read_text()), (False, "kept", '{"oauthAccount": 1}'))
        for name in ("skills", "plans", "tasks"): self.assertEqual(os.readlink(home / name), str(own / name))

    def test_a_sign_in_that_fails_leaves_no_account_and_an_older_one_as_it_was(self):
        self.stand_in("claude", 1)
        self.assertIn("did not finish", self.refused("add", "claude"))
        self.assertEqual((fc_accounts.accounts(), list(fc_accounts.root().iterdir())), ([], []))
        (self.programs / "claude").unlink()
        with mock.patch.dict(os.environ, {"PATH": str(self.programs)}): self.assertIn("Claude Code is not installed", self.refused("add", "claude"))
        self.assertEqual(list(fc_accounts.root().iterdir()), [])
        self.run_cmd("add", "codex")
        held = fc_accounts.accounts()
        self.stand_in("codex", 1)
        self.assertIn("did not finish", self.refused("signin", held[0]["id"]))
        self.assertEqual((fc_accounts.accounts(), (fc_accounts.home(held[0]["id"]) / "token").exists()), (held, True))

    def test_a_damaged_record_is_named_and_never_overwritten(self):
        self.records.parent.mkdir(parents=True)
        entry = {"id": "a" + "0" * 16, "program": "claude", "name": None}
        for text in ("{", "[]", "{}", *(json.dumps({"accounts": [{**entry, **bad}]}) for bad in ({"id": "../../x"}, {"id": entry["id"] + "\n"}, {"program": "pi"}, {"program": []}, {"name": 1}))):
            self.records.write_text(text)
            with self.subTest(text):
                with self.assertRaisesRegex(ValueError, "accounts.json is not what compose wrote"): fc_accounts.accounts()
                for args in (("add", "claude"), ("rename", entry["id"], "x"), ("remove", entry["id"])): self.assertIn("accounts.json is not", self.refused(*args))
                self.assertEqual((self.records.read_text(), (self.home / "ran").exists()), (text, False))

    def test_rename_list_and_remove_which_never_follows_a_link(self):
        skill = self.home / ".claude" / "skills" / "mine.md"
        skill.parent.mkdir(parents=True, exist_ok=True); skill.write_text("mine")
        self.run_cmd("add", "claude"); self.run_cmd("add", "claude", "--name", "Other")
        first, other = (x["id"] for x in fc_accounts.accounts())
        self.run_cmd("rename", first, "Work")
        for home, said in ((fc_accounts.home(first), "Claude Code account Work"), (self.home / ".claude", "")):  # what `crew start` and `run` name
            with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}): self.assertEqual((fc_accounts.named_in_use("claude"), fc_accounts.named_in_use(None)), (said, ""))
        listed = lambda: [(x["id"], x["program"], x["name"]) for x in json.loads(self.run_cmd("list", "--json"))]
        self.assertEqual(listed(), [("default", "claude", None), (first, "claude", "Work"), (other, "claude", "Other"), ("default", "codex", None), ("default", "grok", None)])
        self.assertTrue((fc_accounts.home(first) / "skills" / "mine.md").exists())
        self.run_cmd("remove", first)
        self.assertEqual((fc_accounts.home(first).exists(), skill.read_text(), [x["id"] for x in fc_accounts.accounts()]), (False, "mine", [other]))
        for args in (("remove", first), ("remove", "default"), ("signin", first), ("rename", first, "x")): self.assertIn("no account", self.refused(*args))

    def test_remove_signs_the_account_out_first_and_never_the_persons_own_sign_in(self):
        for program, command in (("claude", "auth logout"), ("codex", "logout"), ("grok", "logout")):
            for own in (None, "", str(self.home / ".claude")):  # what the program's variable says where `remove` is run
                with self.subTest(program, own=own), mock.patch.dict(os.environ, dict.fromkeys(SIGN_IN_VARS, "x")), mock.patch("sys.stderr", io.StringIO()) as err:
                    os.environ.pop(fc_accounts.PROGRAMS[program], None)
                    if own is not None: os.environ[fc_accounts.PROGRAMS[program]] = own
                    self.run_cmd("add", program)
                    signed_in = (self.home / "ran").read_text().splitlines()[1]
                    self.run_cmd("remove", fc_accounts.accounts()[0]["id"])
                    self.assertEqual((self.home / "ran").read_text().splitlines(), [command, signed_in])
                    self.assertEqual((Path(signed_in).exists(), fc_accounts.accounts(), err.getvalue()), (False, [], ""))
        self.run_cmd("add", "claude")
        folder = fc_accounts.home(fc_accounts.accounts()[0]["id"])
        folder.rename(self.home / "moved"); folder.symlink_to(self.home / ".claude"); (self.home / "ran").unlink()
        self.assertIn("is a link", self.refused("remove", folder.name))
        self.assertEqual(((self.home / "ran").exists(), len(fc_accounts.accounts())), (False, 1))

    def test_a_sign_in_names_what_the_account_keeps_for_itself(self):
        self.run_cmd("add", "claude")
        account = fc_accounts.accounts()[0]["id"]
        for folder in (self.home / ".claude", fc_accounts.home(account)):
            for name in ("CLAUDE.md", "keybindings.json"): (folder / name).write_text("x")
        (fc_accounts.home(account) / "agents").mkdir()  # the person has none: nothing to share
        with mock.patch("sys.stderr", io.StringIO()) as err: self.run_cmd("signin", account)
        self.assertEqual([l.split(" is ")[0] for l in err.getvalue().splitlines()], [str(fc_accounts.home(account) / n) for n in ("CLAUDE.md", "keybindings.json")])

    def test_a_codex_account_trusts_composes_hooks_through_its_links(self):
        own = self.home / ".codex"; own.mkdir()
        with mock.patch.dict(os.environ): os.environ.pop("CODEX_HOME", None); fc_links.write_hooks("codex", fc_core.CLI_CHECKOUT)
        (own / "config.toml").write_text('experimental_bearer_token = "sk-or-v1-0123456789abcdef0123456789abcdef"\n'); (own / "config.toml").chmod(0o600)
        self.run_cmd("add", "codex")
        home = fc_accounts.home(fc_accounts.accounts()[0]["id"])
        def trusted():
            with mock.patch.dict(os.environ, {"CODEX_HOME": str(home)}): return fc_checks.hooks_ok("codex", fc_core.CLI_CHECKOUT)
        config = (own / "config.toml").read_text()
        self.assertEqual((trusted(), (home / "config.toml").is_symlink(), (own / "config.toml").stat().st_mode & 0o777), ((True, ""), True, 0o600))
        self.assertTrue(config.startswith('experimental_bearer_token = "sk-or-v1-0123456789abcdef0123456789abcdef"\n'))
        self.assertIn(f"{home.resolve()}/hooks.json:pre_tool_use:0:0", config)
        seen, replace = [], os.replace
        with mock.patch.object(os, "replace", lambda a, b: (seen.append(os.stat(a).st_mode & 0o777), replace(a, b))): fc_links._write(home / "config.toml", config + "\n")
        self.assertEqual(seen, [0o600])  # never open to others, not even for a moment
        (own / "config.toml").write_text(""); (home / "hooks.json").unlink()  # before a teammate starts: links and trust are put back
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(home)}): fc_links.trust_account("codex")
        self.assertEqual((trusted(), (home / "hooks.json").is_symlink()), ((True, ""), True))
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(own)}): fc_links.trust_account("codex")  # the person's own is setup's, never this
        self.assertNotIn(f"{own.resolve()}/hooks.json", (own / "config.toml").read_text())
        (own / "hooks.json").write_text("{")
        with mock.patch("sys.stderr", io.StringIO()) as err: self.run_cmd("signin", home.name)  # the sign-in stands
        self.assertIn("hooks.json", err.getvalue())

    def test_an_account_whose_sign_out_fails_is_removed_and_the_person_is_told(self):
        popen = fc_accounts.subprocess.Popen
        def slow(argv, **k):
            if argv[1:] == ["logout"]: raise fc_accounts.subprocess.TimeoutExpired(argv, 30)
            return popen(argv, **k)
        for how, broken in (("fails", lambda: self.stand_in("codex", 1)), ("missing", (self.programs / "codex").unlink), ("hangs", lambda: None)):
            self.stand_in("codex")
            self.run_cmd("add", "codex")
            broken()
            with self.subTest(how), mock.patch.object(fc_accounts.subprocess, "Popen", slow if how == "hangs" else popen), \
                    mock.patch.dict(os.environ, {"PATH": f"{self.programs}:/bin:/usr/bin"}), mock.patch("sys.stderr", io.StringIO()) as err:
                self.run_cmd("remove", fc_accounts.accounts()[0]["id"])
                self.assertIn("sign-in may still be stored on this Mac", err.getvalue())
                self.assertEqual((fc_accounts.accounts(), list(fc_accounts.root().iterdir())), ([], []))

    def test_an_account_that_cannot_be_recorded_is_signed_out_again(self):
        with mock.patch.object(fc_accounts, "_changing", side_effect=OSError("disk full")): self.assertEqual(self.refused("add", "codex"), "disk full")
        self.assertEqual(((self.home / "ran").read_text().splitlines()[0], list(fc_accounts.root().iterdir())), ("logout", []))

    def test_a_sign_in_that_ends_badly_is_signed_out_again_when_its_program_was_started(self):
        popen, ran, signals = fc_accounts.subprocess.Popen, [], (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        handlers = lambda: [signal.getsignal(s) for s in signals]
        def cut(argv, **k):
            ran.append(argv[1:])
            if argv[1:] == ["login"]: raise KeyboardInterrupt
            if argv[1:] == ["logout"]: self.assertEqual(handlers(), [signal.SIG_IGN] * 3)  # a second Ctrl-C does not cut the sign-out short
            return popen(argv, **k)
        with mock.patch.object(fc_accounts.subprocess, "Popen", cut), mock.patch("sys.stderr", io.StringIO()) as err: self.refused("add", "codex")
        self.assertEqual((signal.SIG_IGN in handlers(), "Signing out" in err.getvalue()), (False, True))
        self.stand_in("claude", 1)  # it stores its sign-in, then fails
        with mock.patch.object(fc_accounts.subprocess, "Popen", cut), mock.patch("sys.stderr", io.StringIO()): self.refused("add", "claude")
        (self.programs / "grok").unlink()
        with mock.patch.object(fc_accounts.subprocess, "Popen", cut), mock.patch.dict(os.environ, {"PATH": str(self.programs)}): self.refused("add", "grok")
        self.assertEqual((ran, list(fc_accounts.root().iterdir())), ([["login"], ["logout"], ["auth", "login"], ["auth", "logout"]], []))

    def test_an_add_that_is_ended_by_a_signal_leaves_no_folder_and_no_sign_in(self):
        """Simulated in this process, which gets no signal and ends nothing: the handler `main` installed is called at the moment the signal would come, `ps` names
        made-up children, os.kill only writes down whom it would end, and os._exit keeps what is left at that moment and raises."""
        class Gone(BaseException): pass
        pids = []
        me, popen, write, did, left = os.getpid(), fc_accounts.subprocess.Popen, fc_core.atomic_write, [], []
        table = {me: (1, me, "s"), 7000001: (me, me, "s"), 7000002: (7000001, me, "s"), 7000003: (1, 7000003, "s")}  # the sign-in, what it started, a stranger
        def kill(pid, sig):
            if not sig: raise ProcessLookupError
            did.append((pid, sig))
        def gone(code):
            left.append((code, list(did), [p.name for p in fc_accounts.root().iterdir()])); raise Gone
        def ended(moment, *args, table=table):
            """What was done, and which account folders are left, when the signal comes at `moment` of the command."""
            come = lambda: signal.getsignal(sig)(sig, None)
            def program(argv, **k):
                did.append((*argv[1:], signal.getsignal(sig) == signal.SIG_IGN))
                started = popen(argv, **k)
                if moment == "sign-in" and argv[1:] == ["login"]:
                    wait = started.wait
                    def interrupted(*_):
                        started.wait = wait
                        wait(); pids.append(started.pid); come()
                    started.wait = interrupted
                return started
            def record(*a, **k):
                write(*a, **k)
                if moment == "recorded": come()
            did.clear(); left.clear(); pids.clear()
            with mock.patch.object(fc_accounts.subprocess, "Popen", program), mock.patch.object(fc_core, "atomic_write", record), mock.patch.object(fc_proc, "_table", return_value=table), \
                    mock.patch.object(os, "kill", kill), mock.patch.object(os, "_exit", gone), self.assertRaises(Gone): self.run_cmd(*args)
            return left[0]
        self.addCleanup(fc_proc.STOP.clear)
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT): self.addCleanup(signal.signal, s, signal.getsignal(s))
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig):
                fc_accounts.file().unlink(missing_ok=True)
                self.assertEqual(ended("sign-in", "add", "codex"), (128 + sig, [("login", False), (7000001, signal.SIGTERM), (7000002, signal.SIGTERM), ("logout", True)], []))  # True: a second signal is ignored
                self.assertEqual(ended("sign-in", "add", "codex", table={})[1:], ([("login", False), (pids[0], signal.SIGTERM), ("logout", True)], []))  # `ps` did not answer: at least the sign-in itself
                self.assertNotIn(("logout", True), ended("recorded", "add", "codex")[1])
                listed = [x["id"] for x in fc_accounts.accounts()]
                self.assertEqual((len(listed), left[0][2]), (1, listed))
                self.assertEqual(ended("sign-in", "signin", *listed)[1:], ([("login", False)], listed))
                self.run_cmd("remove", *listed)

    def test_an_agent_can_change_no_account(self):
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            for args in (("add", "claude"), ("signin", "x"), ("rename", "x", "y"), ("remove", "x")): self.assertTrue(self.refused(*args).startswith("This is the person's to decide"), args)
        self.assertFalse(self.records.parent.exists())


if __name__ == "__main__":
    unittest.main()
