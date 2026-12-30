import hermetic  # first: no test sees the real home
import base64, contextlib, io, json, os, subprocess, sys, tarfile, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock
# tests/test_modules.py fails a test file without the next line
os.environ["HERDR_ENV"] = ""
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import fc_accounts, fc_choice, fc_config, fc_core, fc_implement, fc_models, fc_proc, fc_readguard, fc_retro, fc_turnhost, fc_vhost  # noqa: E402

# A stand-in for ssh: the "host" is a second folder with a HOME and an environment of its own, as a real login has: nothing of this process's gets there.
# <host>/down makes it fail as an unreachable host does. With <host>/cut there, a turn's connection dies as soon as pi has started, or, when that file
# says "wait", once <host>/drop appears; what ran on the host is left running, reading a standard input that has closed.
SSH = """#!{python}
import os, subprocess, sys, time
host = {host!r}
args = sys.argv[1:]
while args[0] == "-o":
    args = args[2:]
with open(host + "/ssh.log", "a") as f:
    f.write(repr(args) + "\\n")
if os.path.exists(host + "/down"):
    sys.exit(255)
env = {{"HOME": host, "SHELL": "/bin/sh", "PATH": "/usr/bin:/bin", "TMPDIR": host + "/tmp", "COMPOSE_TEST_GUARD": {guard!r}, "HERDR_ENV": "1", "HERDR_PANE_ID": "p1"}}
argv = ["/bin/sh", "-c", " ".join(args[1:])]
if "hostrun turn" not in args[1] or not os.path.exists(host + "/cut"):
    os.execve(argv[0], argv, env)
p = subprocess.Popen(argv, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
until = host + ("/drop" if open(host + "/cut").read() == "wait" else "/pids")
for _ in range(400):
    if os.path.exists(until):
        break
    time.sleep(0.05)
os._exit(255)
"""
# A stand-in for pi: it notes what it was given, does what <host>/act.py says, and answers as pi's JSON events do.
PI = """#!{python}
import json, os, subprocess, sys, time
host, out = os.environ["HOME"], {{"reply": "done", "error": None}}
guard = os.environ.get("COMPOSE_READGUARD", "")
with open(host + "/pi.jsonl", "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "key": os.environ.get("OPENROUTER_API_KEY"), "guard": json.load(open(guard.split()[-1])) if guard else None}}) + "\\n")
exec(open(host + "/act.py").read())
if not out["error"]:
    print(json.dumps({{"type": "message_update", "usage": {{"input": 100, "output": 20, "cost": {{"total": 0.5}}}}}}))
end = {{"role": "assistant", "content": [{{"type": "text", "text": out["reply"]}}]}} if not out["error"] else {{"role": "assistant", "content": [], "stopReason": "error", "errorMessage": out["error"]}}
print(json.dumps({{"type": "message_end", "message": end}}))
"""
MODEL = "pi:openrouter/some/model"
KEY_HERE, KEY_THERE = "sk-or-this-mac-0123456789", "sk-or-the-host-0123456789"


def tool(path, text):
    path.write_text(text)
    path.chmod(0o755)


def tree(folder):
    return {str(p.relative_to(folder)): os.readlink(p) if p.is_symlink() else p.read_text() for p in sorted(folder.rglob("*")) if p.is_symlink() or p.is_file()}


class Host(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()).resolve()
        self.host, self.wt, self.bin = self.dir / "host", self.dir / "worktrees" / "T1", self.dir / "host" / "bin"
        for d in (self.host / "tmp", self.host / ".compose", self.bin, self.wt / "sub"):
            d.mkdir(parents=True)
        tool(self.dir / "ssh", SSH.format(python=sys.executable, host=str(self.host), guard=os.environ["COMPOSE_TEST_GUARD"]))
        tool(self.bin / "pi", PI.format(python=sys.executable))
        tool(self.bin / "compose", f'#!/bin/sh\nexec {sys.executable} {ROOT}/bin/compose "$@"\n')
        tool(self.bin / "caffeinate", '#!/bin/sh\necho "$*" >> "$HOME/awake"\n')
        # the login shell's PATH holds the stand-ins and the system alone, so no program of the real machine is ever found
        (self.host / ".profile").write_text(f'echo "Welcome to the host"\nexport PATH="{self.bin}:{hermetic.guard_dir()}:/usr/bin:/bin:/usr/sbin:/sbin"\n')
        self.config({"workspace": "home", "workspaces": {"home": {}, "work": {}}})
        (self.host / ".compose" / "auth.json").write_text(json.dumps({"workspaces": {"work": {"openrouter": KEY_THERE}, "home": {"openrouter": "sk-or-another-one-012345"}}}))
        for name, text in (("a.txt", "a\n"), ("gone.txt", "gone\n"), ("sub/b.txt", "b\n"), (".env", "SECRET=1\n")):
            (self.wt / name).write_text(text)
        self.log = self.dir / "results" / "T1.test.log"
        self.log.parent.mkdir()
        self.log.write_text("the failure\n")
        self.act("")
        for p in (mock.patch.dict(os.environ, {"COMPOSE_SSH": str(self.dir / "ssh"), "OPENROUTER_API_KEY": KEY_HERE}), mock.patch.object(fc_config, "WORKSPACE", "work"),
                  mock.patch.object(fc_core, "LEDGER", fc_core.Ledger()), mock.patch.object(fc_proc, "settle"),  # what the stand-in for ssh leaves is the host's to end; no test signals a process
                  mock.patch.object(fc_vhost, "tracked", side_effect=lambda wt: [n for n in tree(Path(wt)) if n != ".env"])):
            p.start(); self.addCleanup(p.stop)

    def config(self, cfg):
        (self.host / ".compose" / "config.json").write_text(json.dumps(cfg))

    def act(self, code):
        (self.host / "act.py").write_text(code)

    def turn(self, prompt="do it", session=None, timeout=60, model=MODEL):
        return fc_turnhost.turn("air", self.wt, model, prompt, session, None, timeout)

    def ran(self):
        return [json.loads(l) for l in (self.host / "pi.jsonl").read_text().splitlines()]

    def copy(self):
        return Path(self.ran()[-1]["cwd"])


class Turn(Host):
    def test_what_the_turn_changed_comes_back_and_nothing_else_and_it_is_booked_once(self):
        self.act("open('a.txt', 'w').write('edited'); os.remove('gone.txt'); os.makedirs('new/deep'); open('new/deep/c.sh', 'w').write('c'); os.chmod('new/deep/c.sh', 0o755)\n"
                 "os.makedirs('graft'); open('graft/INDEX.md', 'w').write('trail made this')")
        with mock.patch.object(fc_config, "EFFORTS", {MODEL: "high"}):
            session, reply, tools, usage = self.turn()
        self.assertEqual(tree(self.wt), {".env": "SECRET=1\n", "a.txt": "edited", "new/deep/c.sh": "c", "sub/b.txt": "b\n"})
        self.assertTrue(os.access(self.wt / "new/deep/c.sh", os.X_OK))
        self.assertEqual((reply, tools, usage), ("done", 0, {"tokens_in": 100, "tokens_out": 20, "cost": 0.5}))
        self.assertEqual(fc_core.LEDGER.rows, {"openrouter": {"calls": 1, "tokens_in": 100, "tokens_out": 20, "cost": 0.5, "priced": True}})
        ran = self.ran()[0]
        self.assertEqual(ran["key"], KEY_THERE)  # the named workspace's own key there, though another workspace is the active one
        self.assertEqual(json.loads((self.host / ".compose" / "config.json").read_text())["workspace"], "home")
        self.assertEqual(ran["argv"][ran["argv"].index("--thinking") + 1], "high")
        self.assertEqual(self.copy().parent, self.host / ".compose" / "build")
        self.assertFalse((self.copy() / ".env").exists())  # git ignores it and the guard does not allow it
        if sys.platform == "darwin":
            self.assertIn("-dims -w", (self.host / "awake").read_text())
        self.assertEqual([p.name for p in self.wt.parent.iterdir()], ["T1"])  # nothing is left beside the clone

    def test_no_key_of_this_mac_is_sent(self):
        self.act("subprocess.run(['cp', '-R', host + '/.compose/build', host + '/seen'])")
        self.turn(f"the key is {KEY_HERE}")
        sent = b"".join(p.read_bytes() for p in (self.host / "seen").rglob("*") if p.is_file())
        self.assertNotIn(KEY_HERE.encode(), sent + (self.host / "ssh.log").read_bytes())
        self.assertNotIn(KEY_HERE, json.dumps(self.ran()))

    def test_paths_and_the_guard_name_the_copy_there_and_the_clone_here(self):
        (self.wt / ".reads").mkdir(); (self.wt / ".reads" / "old.txt").write_text("old")
        missing = self.dir / "results" / "none.log"
        fc_readguard.write_guard(self.wt, ["a.txt", ".env"], "", extra=[self.log, missing, self.wt / ".reads" / "old.txt"])
        self.act("def ask(path): return subprocess.run(guard, shell=True, input=json.dumps({'tool': 'read', 'args': {'path': path}}), capture_output=True, text=True).stdout\n"
                 "words = sys.argv[-1].split()\n"
                 "out['reply'] = json.dumps({'prompt': sys.argv[-1], 'log': open(words[1].rstrip('.')).read(), 'refused': [bool(ask(p)) for p in ('a.txt', '.env', words[1].rstrip('.'), 'sub/b.txt', '/etc/hosts')]})")
        prompt = f"{self.wt}/a.txt {self.log}. {missing}"
        reply = json.loads(self.turn(prompt)[1])
        self.assertEqual(reply, {"prompt": prompt, "log": "the failure\n", "refused": [False, False, False, True, True]})
        ran = self.ran()[0]
        copy, beside = str(self.copy()), f"{self.copy()}.beside"
        self.assertEqual(ran["argv"][-1], f"{copy}/a.txt {beside}{self.log}. {beside}{missing}")
        self.assertEqual(ran["guard"]["root"], copy)
        self.assertEqual(sorted(ran["guard"]["allow"]), sorted([f"{copy}/a.txt", f"{copy}/.env", f"{copy}/.reads/old.txt", f"{beside}{self.log}", f"{beside}{missing}"]))
        self.assertEqual(fc_readguard.refused(self.wt), 2)  # the run counts them here

    def test_the_next_turn_goes_on_in_the_session_and_in_exactly_the_clones_files(self):
        first = self.turn()[0]
        (self.wt / "a.txt").write_text("changed here"); (self.wt / "gone.txt").unlink()
        (self.copy() / "left.txt").write_text("left there")
        self.act("out['reply'] = ' '.join(sorted(os.listdir('.'))) + ' ' + open('a.txt').read()")
        session, reply, _, _ = self.turn(session=first)
        argv = self.ran()[1]["argv"]
        self.assertEqual((session, argv[argv.index("--session-id") + 1]), (first, first))
        self.assertEqual(reply, "a.txt sub changed here")
        self.assertEqual(self.ran()[0]["cwd"], self.ran()[1]["cwd"])
        self.assertNotEqual(fc_turnhost.copy_name(self.wt), fc_turnhost.copy_name(self.dir / "other" / "T1"))

    def test_an_end_without_success_is_raised_here_as_the_same_turn_here_would(self):
        edit = "open('a.txt', 'w').write('half'); "
        self.act(edit + "sys.stderr.write('429'); out['reply'] = ''")
        with self.assertRaises(fc_models.RateLimited) as c:
            self.turn()
        self.assertEqual(c.exception.usage, {"tokens_in": 100, "tokens_out": 20, "cost": 0.5})
        self.assertEqual(fc_core.LEDGER.rows["openrouter"]["cost"], 0.5)
        self.assertEqual((self.wt / "a.txt").read_text(), "half")  # the run tests what a cut turn left, as it does here
        self.act("out['error'] = '402 payment required'")
        with self.assertRaises(fc_models.PaymentRequired) as c:
            self.turn()
        self.assertIn("openrouter", c.exception.provider)
        self.act(f"out['error'] = 'bad key {KEY_THERE}'")
        with self.assertRaises(RuntimeError) as c:
            self.turn()
        self.assertIn("bad key <redacted>", str(c.exception))
        self.act("open('a.txt', 'w').write('late'); sys.stdout.flush(); time.sleep(30)")
        with self.assertRaises(subprocess.TimeoutExpired):
            self.turn(timeout=1)
        self.assertEqual((self.wt / "a.txt").read_text(), "late")

    def test_a_turn_whose_connection_ends_takes_all_it_started_with_it_and_leaves_the_clone(self):
        self.act("open('a.txt', 'w').write('half')\nkid = subprocess.Popen(['sleep', '60'], start_new_session=True)\ntime.sleep(1.5)\n"  # past one look of the watch at what pi started
                 "open(host + '/pids.new', 'w').write(f'{os.getpid()} {kid.pid}'); os.rename(host + '/pids.new', host + '/pids')\ntime.sleep(60)")
        before = tree(self.wt)
        def gone(pid):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
        def pause():
            while not (self.host / "pids").exists():
                time.sleep(0.05)
            fc_proc.pause_task("T1")
        self.addCleanup(fc_proc.resume_task, "T1"); self.addCleanup(setattr, fc_proc.TASK, "id", None)
        for how, raised in (("", fc_turnhost.Lost), ("wait", fc_proc.Paused)):  # the network goes; a pause here ends ssh
            with self.subTest(raised.__name__):
                (self.host / "pids").unlink(missing_ok=True)
                (self.host / "cut").write_text(how)
                fc_proc.TASK.id = "T1"
                if how:
                    threading.Thread(target=pause, daemon=True).start()
                # no test ends a process: what a pause ends here is the stand-in for ssh, which drops the line by itself, and the host's compose ends the rest
                with mock.patch.object(fc_proc, "kill_group", side_effect=lambda *a: (self.host / "drop").touch()), self.assertRaises(raised):
                    self.turn()
                pids = [int(p) for p in (self.host / "pids").read_text().split()]
                for _ in range(200):
                    if all(map(gone, pids)):
                        break
                    time.sleep(0.05)
                self.assertTrue(all(map(gone, pids)))
                self.assertEqual(tree(self.wt), before)

    def test_the_persons_own_opencode_config_stays_here_unless_head_holds_the_very_file(self):
        (self.wt / "opencode.json").write_text("{}")
        fc_readguard.write_guard(self.wt, ["a.txt", "opencode.json"], "", extra=[self.wt / "opencode.json"])
        self.act("out['reply'] = str(os.path.exists('opencode.json'))")
        for held in (False, True):
            with mock.patch.object(fc_turnhost, "committed", return_value=held) as asked:
                self.assertEqual(self.turn()[1], str(held))
            asked.assert_called_with(self.wt, "opencode.json")
        for listed, held in (("", False), ("100644 blob abc\topencode.json\n", False), ("100644 blob def\topencode.json\n", True)):  # the bytes on disk against HEAD's
            with mock.patch.object(fc_core, "sh", side_effect=[mock.Mock(stdout=listed), mock.Mock(stdout="def\n")]):
                self.assertIs(fc_turnhost.committed(self.wt, "opencode.json"), held)

    def test_files_that_cannot_be_taken_over_or_read_hide_neither_the_end_of_the_turn_nor_its_cost(self):
        link = "os.symlink('sub', 'l'); "
        self.act(link + "sys.stderr.write('429'); out['reply'] = ''")
        with self.assertRaisesRegex(fc_models.RateLimited, "rate-limited.*l is a link") as c:
            self.turn()
        self.assertEqual(c.exception.usage["cost"], 0.5)
        self.act(link + "out['error'] = '402 payment required'")
        with self.assertRaisesRegex(fc_models.PaymentRequired, "payment required.*l is a link"):
            self.turn()
        self.act("os.chmod('a.txt', 0)")
        with self.assertRaisesRegex(RuntimeError, "could not be read"):
            self.turn()
        self.assertEqual(fc_core.LEDGER.rows["openrouter"]["calls"], 2)
        before = tree(self.wt)
        for n, act in enumerate(("os.chmod('sub', 0)", "os.chmod('sub', 0o444)", "import shutil; shutil.rmtree(os.getcwd())",
                                  "import shutil; at = os.getcwd(); shutil.rmtree(at); os.symlink(host + '/bin', at)", "os.chmod('.', 0)", "os.chmod('.', 0)"), 3):  # what cannot be read was not deleted
            with self.subTest(act):
                self.act(act)
                with self.assertRaisesRegex(RuntimeError, "could not be read"):
                    self.turn()
                self.assertEqual((tree(self.wt), fc_core.LEDGER.rows["openrouter"]["calls"]), (before, n))

    def test_a_task_that_installs_is_never_sent(self):
        fc_readguard.write_guard(self.wt, ["a.txt"], "", installs=["npm"])
        with self.assertRaisesRegex(RuntimeError, "install"):
            self.turn()
        self.assertFalse((self.host / "ssh.log").exists())


class Place(unittest.TestCase):
    """What comes back is checked whole before the first file is touched."""
    def setUp(self):
        self.wt = Path(tempfile.mkdtemp()).resolve() / "T1"
        self.outside = self.wt.parent / "outside"
        for d in (self.wt / "sub", self.outside):
            d.mkdir(parents=True)
        (self.wt / "a.txt").write_text("a"); (self.wt / "sub" / "b.txt").write_text("b"); (self.wt / "kept").write_text("ignored")
        (self.wt / "node_modules").symlink_to(self.outside)

    def place(self, entries, gone=(), sent=("a.txt", "sub/b.txt")):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            for name, what in entries:
                m = tarfile.TarInfo(name)
                if isinstance(what, tuple):
                    m.type, m.linkname = what
                    tar.addfile(m)
                else:
                    m.size = len(what)
                    tar.addfile(m, io.BytesIO(what))
        fc_turnhost.place(self.wt, base64.b64encode(buf.getvalue()).decode(), list(gone), set(sent))

    def test_an_answer_that_would_reach_past_the_clones_own_files_is_refused_whole(self):
        link = lambda to: (tarfile.SYMTYPE, to)
        bad = {"absolute": ([(str(self.outside / "x"), b"x")], ()), "up": ([("../outside/x", b"x")], ()), "up inside": ([("sub/../../outside/x", b"x")], ()),
               "git": ([(".git/hooks/pre-commit", b"x")], ()), "git in another case": ([("sub/.GIT/config", b"x")], ()), "compose": ([(".compose/x", b"x")], ()),
               "link up": ([("l", link("../outside"))], ()), "link inside": ([("l", link("sub"))], ()), "two links that leave together": ([("b", link(".")), ("l", link("b/.env"))], ()),
               "a name in two forms": ([("caf\u00e9", link("sub")), ("cafe\u0301/vendor/x", b"x")], ()), "a file in two forms": ([("\u00e9", b"1"), ("e\u0301", b"2")], ()),
               "through a file in another form": ([("\u00e9", b"1"), ("E\u0301/x", b"2")], ()), "over a file it never had": ([("kept", b"x")], ()),
               "through the clone's link": ([("node_modules/x", b"x")], ()), "through its own link": ([("l", link("sub")), ("L/x", b"x")], ()),
               "hard link": ([("l", (tarfile.LNKTYPE, "a.txt"))], ()), "device": ([("l", (tarfile.CHRTYPE, ""))], ()), "twice": ([("n", b"1"), ("n", b"2")], ()),
               "a folder with files it never had": ([("sub", b"x")], ()), "a file as a folder": ([("a.txt/x", b"x")], ()),
               "deletes up": ([], ["../outside/keep"]), "deletes what was not sent": ([], ["kept"])}
        for why, (entries, gone) in bad.items():
            with self.subTest(why):
                self.setUp()
                (self.outside / "keep").write_text("keep"); (self.wt / "sub" / "vendor").symlink_to(self.outside)
                before = tree(self.wt.parent)
                try:
                    self.place([("a.txt", b"new"), *entries] if entries else entries, gone)
                except RuntimeError:
                    self.assertEqual(tree(self.wt.parent), before)
                else:
                    self.fail("it was taken over")

    def test_a_file_or_a_link_becomes_a_folder_and_a_folder_a_file(self):
        (self.wt / "l").symlink_to("sub")
        self.place([("a.txt/x", b"x"), ("sub", b"now a file"), ("l/b.txt", b"real")], ["a.txt", "sub/b.txt", "l"], ("a.txt", "sub/b.txt", "l"))
        self.assertEqual(tree(self.wt), {"a.txt/x": "x", "l/b.txt": "real", "kept": "ignored", "node_modules": str(self.outside), "sub": "now a file"})

    def test_an_error_half_way_puts_everything_back(self):
        (self.wt / "ro").mkdir(); (self.wt / "ro").chmod(0o555)
        self.addCleanup((self.wt / "ro").chmod, 0o755)
        before = tree(self.wt.parent)
        with self.assertRaises(OSError):
            self.place([("a.txt", b"new"), ("new/deep/x", b"x"), ("ro/x", b"x")], ["sub/b.txt"])
        self.assertEqual(tree(self.wt.parent), before)
        self.assertFalse((self.wt / "new").exists())

    def test_an_interrupt_at_any_rename_loses_no_file(self):
        real = os.rename
        for after in (False, True):
            for nth in range(1, 9):
                self.setUp()
                before, calls = tree(self.wt.parent), []
                def cut(a, b):
                    calls.append(a)
                    if len(calls) != nth or after:
                        real(a, b)
                    if len(calls) == nth:
                        raise KeyboardInterrupt
                try:
                    with mock.patch.object(os, "rename", cut):
                        self.place([("a.txt", b"new"), ("new/x", b"x")], ["sub/b.txt"])
                except KeyboardInterrupt:
                    self.assertEqual(tree(self.wt.parent), before, (after, nth))
                else:
                    break
            self.assertEqual(nth, 5)  # two files moved aside and two moved in: each was cut once

    def test_what_cannot_be_put_back_is_named_and_kept_and_the_rest_is_put_back(self):
        (self.wt / "ro").mkdir(); (self.wt / "ro").chmod(0o555)
        self.addCleanup((self.wt / "ro").chmod, 0o755)
        real = os.rename
        def stuck(a, b):
            if Path(b) == self.wt / "a.txt" and Path(a).name.startswith("old"):
                raise OSError("stuck")
            real(a, b)
        with mock.patch.object(os, "rename", stuck), self.assertRaisesRegex(RuntimeError, "a.txt") as c:
            self.place([("a.txt", b"new"), ("ro/x", b"x")], ["sub/b.txt"])
        self.assertNotIn("sub/b.txt", str(c.exception))
        self.assertEqual((self.wt / "sub" / "b.txt").read_text(), "b")
        kept = next(self.wt.parent.glob("T1.back-*"))
        self.assertIn(str(kept), str(c.exception))
        self.assertIn("a", [p.read_text() for p in kept.iterdir()])

    def test_a_folder_that_cannot_be_read_is_not_taken_for_an_empty_one(self):
        (self.wt / "sub").chmod(0o300)  # it can be moved, only not listed
        with self.assertRaises(OSError):
            self.place([("sub", b"x")])
        (self.wt / "sub").chmod(0o755)
        self.assertEqual((self.wt / "sub" / "b.txt").read_text(), "b")

    def test_no_file_is_moved_in_where_its_real_folder_is_outside_whatever_the_check_said(self):
        with mock.patch.object(fc_turnhost, "_why_not", return_value=None), self.assertRaises(RuntimeError):
            self.place([("node_modules/x", b"x")])
        self.assertEqual(list(self.outside.iterdir()), [])


class Pick(unittest.TestCase):
    def test_the_machine_with_the_fewest_live_tasks_takes_it_and_the_first_named_on_a_tie(self):
        pick = fc_turnhost.pick
        self.assertEqual(pick(["air", "here", "box"], {}, ""), "air")
        self.assertEqual(pick(["air", "here", "box"], {"air": 2, "here": 1, "box": 1}, ""), "here")
        self.assertEqual(pick(["air", "here"], {"here": 9}, "Codex runs on an account of this Mac"), "here")
        with self.assertRaisesRegex(ValueError, "^Codex runs on an account of this Mac, and .*may not run on this Mac"):
            pick(["air"], {}, "Codex runs on an account of this Mac")
        with self.assertRaisesRegex(ValueError, "^No machine"):
            pick([], {}, "")


ACCOUNT, MANAGER = "a" + "1" * 16, "m" + "1" * 16


class Machines(unittest.TestCase):
    """The machines of a manager answer from `self.lacking`, {host: a model it cannot run}, and not at all while they are in `self.off`."""
    def setUp(self):
        self.asked, self.said, self.lacking, self.off = [], [], {}, set()
        def problem(host, models, workspace):
            self.asked.append((host, tuple(models)))
            return f"{host} cannot build: no {self.lacking[host]}." if self.lacking.get(host) in models else None
        os.environ.pop("CODEX_HOME", None)
        os.environ.update(COMPOSE_HOST_WAIT="5", COMPOSE_HOST_POLL="0.1")  # no wait of a test goes on for hours
        for p in (mock.patch.object(fc_turnhost, "problem", problem), mock.patch.object(fc_vhost, "reachable", lambda host: host not in self.off), mock.patch.object(fc_core, "say", self.said.append)):
            p.start(); self.addCleanup(p.stop)

    def manager(self, *machines, **more):
        fc_choice.file().parent.mkdir(parents=True, exist_ok=True)
        fc_choice.file().write_text(json.dumps({"managers": {MANAGER: {"accounts": {}, **({"machines": list(machines)} if machines else {}), **more}}}))
        os.environ["COMPOSE_MANAGER_ID"] = MANAGER
        return fc_turnhost.spread()

    def codex_on_an_account(self):
        os.environ["CODEX_HOME"] = str(fc_accounts.home(ACCOUNT))


def place(spread, tid, model="m1", installs=False, lost=None):
    return spread.place({"id": tid}, model, installs, lost)


class Spread(Machines):
    def test_a_session_with_no_manager_and_a_manager_with_no_machines_have_none(self):
        os.environ.pop("COMPOSE_MANAGER_ID", None)
        self.assertIsNone(fc_turnhost.spread())
        self.assertIsNone(self.manager())
        self.assertEqual(self.asked, [])

    def test_each_machine_is_asked_once_and_one_that_is_not_ready_is_said_and_gets_nothing(self):
        self.codex_on_an_account()
        self.lacking = {"box": "m2"}
        s, tasks = self.manager("me@air", "box"), [{"id": "1", "model": "m1", "files": []}]
        self.assertIsNone(s.start(Path("/none"), tasks, {"m1", "m2", "codex", None}))
        self.assertEqual(sorted(self.asked), [("box", ("m1", "m2")), ("me@air", ("m1", "m2"))])  # Codex's work never leaves this Mac
        self.assertEqual(len(self.said), 1); self.assertIn("box cannot build: no m2.", self.said[0])
        self.assertEqual([place(s, t)[0] for t in "12"], ["me@air"] * 2)
        self.assertEqual((len(self.asked), s.name("me@air"), s.name("here")), (2, "air", None))
        self.lacking["me@air"] = "m3"  # of a task that joined the run: it is asked for that model alone
        for _ in range(2):
            self.assertIn("No machine", place(s, "3", "m3")[1])
        self.assertEqual(self.asked[2:], [("me@air", ("m3",))])

    def test_a_run_no_task_of_which_may_run_anywhere_says_why(self):
        self.lacking = {"air": "m1"}
        self.assertIn("No machine", self.manager("air").start(Path("/none"), [{"id": "1", "model": "m1", "files": []}], {"m1"}))
        self.lacking = {}
        self.codex_on_an_account()
        codex, installs = {"id": "1", "model": "codex", "files": []}, {"id": "2", "model": "m1", "files": ["package.json"]}
        why = self.manager("air").start(Path("/none"), [codex, installs], {"codex", "m1"})
        self.assertIn("Codex", why); self.assertIn("install", why)
        self.assertIsNone(self.manager("air").start(Path("/none"), [codex, {**codex, "delete": ["old"]}], {"codex"}))  # a deletion takes no turn
        self.assertIsNone(self.manager("here", "air").start(Path("/none"), [codex, installs], {"codex", "m1"}))

    def test_a_task_counts_on_its_machine_until_it_ends_or_moves(self):
        s = self.manager("here", "air")
        self.assertEqual([place(s, t)[0] for t in "123"], ["here", "air", "here"])
        s.leave("1"); s.leave("1"); s.leave("3")
        self.assertEqual(place(s, "2", installs=True)[0], "here")  # what may install stays on this Mac
        self.assertEqual(place(s, "4")[0], "air")

    def test_a_machine_known_to_be_away_gets_no_task_until_it_answers_again(self):
        s, self.off = self.manager("air", "box"), {"air"}
        self.assertEqual(place(s, "1", lost="air")[0], "box")
        self.assertEqual(place(s, "2")[0], "box")  # air has fewer tasks, and is away
        self.off.clear()
        self.assertEqual(place(s, "3")[0], "air")
        self.assertIn("machine    air answers again", self.said)
        self.lacking, self.off = {"box": "m1"}, {"air"}
        s = self.manager("air", "box")
        with mock.patch.dict(os.environ, {"COMPOSE_HOST_WAIT": "0"}):
            self.assertRegex(place(s, "1", lost="air")[1], "^air did not answer")  # box answers, but cannot run it: it is not waited for
            answers, self.lacking = iter([True, False]), {"air": "m9"}
            with mock.patch.object(fc_vhost, "reachable", lambda host: next(answers)):
                self.assertRegex(place(self.manager("air"), "1", "m9")[1], "^air did not answer")  # it went away while it was asked


class Task(Machines):
    """fc_implement.run_task with everything but its turns quiet. `self.turns` lists each as (machine, model, session, prompt); `self.ends` holds how each
    ends: an exception, or None for an edit. The task's test passes after a turn that ended with None."""
    def setUp(self):
        super().setUp()
        impl, self.proj = fc_implement, Path(tempfile.mkdtemp()).resolve() / ".compose" / "p"
        (self.proj / "results").mkdir(parents=True)
        self.turns, self.ends, self.installs, self.green = [], [], [], False
        ok = lambda out="": subprocess.CompletedProcess("c", 0, out, "")
        def turn(host, wt, model, prompt, session, task, timeout):
            self.turns.append((host, model, session, prompt))
            self.running = json.loads((self.proj / "results" / "7.json").read_text())
            if end := self.ends.pop(0):
                raise end
            self.green = self.ends == []
            return "s1", "done", 1, {"cost": 0.0, "tokens_in": 0, "tokens_out": 0}
        for mod, name, value in ((impl.fc_core, "sh", ok()), (impl.fc_worktree, "task_prefix", "p/"), (impl.fc_worktree, "ready_checkout", None), (impl, "task_base", ("HEAD", "base")),
                                 (impl.fc_worktree, "replace_branch", ""), (impl.fc_pause, "clear_clone", None), (impl.fc_pause, "carry_over", []), (impl.fc_pause, "snapshot", ("ref", [])),
                                 (impl.fc_libapi, "section", ""), (impl.fc_trailpack, "trail_pack", ""), (impl.fc_reads, "resolve", ([], [])), (impl.fc_reads, "grounding", ([], "")),
                                 (impl.fc_readguard, "write_guard", None), (impl.fc_readguard, "refused", 0), (impl.fc_figma, "code_nodes", []), (impl.fc_green, "tree_of", "sha"),
                                 (impl.fc_green, "taken", ""), (impl.fc_green, "record", None), (impl.fc_gate, "branch_budget", (0, [], [])), (impl.fc_gate, "after_checks", []),
                                 (impl.fc_worktree, "dirty_paths", []), (impl.fc_worktree, "adopt_installs", None), (impl.fc_format, "format_files", []), (impl.fc_linear, "linear_event", None),
                                 (impl.fc_reader, "read_failure", ("", None)), (impl.fc_fleet, "close_task", None), (impl.fc_fast, "workflow", None), (impl.fc_layers, "before_roll_up", None)):
            p = mock.patch.object(mod, name, return_value=value); p.start(); self.addCleanup(p.stop)
        for mod, name, fake in ((impl, "implementer", lambda wt, model, prompt, session, task, timeout: turn("here", wt, model, prompt, session, task, timeout)),
                                (fc_turnhost, "turn", turn), (impl.fc_readguard, "installers", lambda wt, files: self.installs),
                                (impl, "run_test", lambda meta, wt: subprocess.CompletedProcess("t", 0 if self.green else 1, "", ""))):
            p = mock.patch.object(mod, name, fake); p.start(); self.addCleanup(p.stop)

    def go(self, spread, *ends, model="m1", attempts=3, fallback="codex"):
        self.ends, self.green = list(ends), False
        (self.proj / "results" / "7.json").unlink(missing_ok=True)
        task = {"id": "7", "title": "T", "files": ["a.js"], "protected": ["a.test.js"], "model": model, "body": "Do it.", "test": "t"}
        if spread:
            off, self.off = self.off, set()
            spread.start(Path("/none"), [task], {model, fallback}); self.off = off  # as the run does before any task
        with mock.patch.object(fc_models, "fallback_for", lambda m: fallback if m == model else None):
            got = fc_implement.run_task(self.proj.parent.parent, self.proj, task, attempts, **({"spread": spread} if spread else {}))
        self.assertEqual(json.loads((self.proj / "results" / "7.json").read_text()), json.loads(json.dumps(got)))
        return got

    def test_a_task_keeps_its_machine_for_all_its_turns_and_its_result_names_it_only_when_it_is_not_this_mac(self):
        got = self.go(self.manager("me@air", "here"), RuntimeError("x"), None)
        self.assertEqual(([t[0] for t in self.turns], got["status"], got["machine"], self.running["machine"]), (["me@air"] * 2, "passed", "air", "air"))
        for spread in (self.manager("here", "air"), None):
            self.assertNotIn("machine", self.go(spread, None)); self.assertNotIn("machine", self.running)
            self.assertEqual(self.turns[-1][0], "here")

    def test_a_fallback_on_a_chosen_account_comes_to_this_mac_or_stops_and_never_runs_on_the_others_own_sign_in(self):
        self.codex_on_an_account()
        limited = fc_models.RateLimited({"cost": 0.0, "tokens_in": 0, "tokens_out": 0}, "rate-limited")
        got = self.go(self.manager("air"), limited)
        self.assertEqual(([t[:2] for t in self.turns], got["status"], got["model"]), ([("air", "m1")], "failed", "m1"))
        self.assertIn("Codex runs on the account", got["log"][-1]["stop"])
        self.turns.clear()
        got = self.go(self.manager("air", "here"), fc_turnhost.Lost("the line went"), limited, None)
        self.assertEqual(([t[:2] for t in self.turns], got["status"], "machine" in got), ([("air", "m1"), ("air", "m1"), ("here", "codex")], "passed", False))

    def test_a_task_that_may_install_ends_before_any_turn_when_this_mac_is_not_allowed(self):
        self.installs = ["npm"]
        got = self.go(self.manager("air"))
        self.assertEqual((self.turns, got["status"], got["attempts"]), ([], "failed", 0))
        self.assertIn("install", got["log"][-1]["stop"])

    def test_a_lost_connection_is_waited_out_and_spends_no_attempt(self):
        answers, lost = iter([False, False, True, True]), fc_turnhost.Lost("the line went")
        with mock.patch.object(fc_vhost, "reachable", lambda host: next(answers)), mock.patch.dict(os.environ, {"COMPOSE_HOST_POLL": "0", "COMPOSE_HOST_WAIT": "20"}):
            got = self.go(self.manager("air"), None, lost, lost, None, attempts=2)
        self.assertEqual((got["status"], got["attempts"], [t[2] for t in self.turns]), ("passed", 2, [None, "s1", None, None]))
        self.assertTrue(self.turns[2][3].startswith(self.turns[0][3]))  # the session may hold half a turn whose edits are gone: a fresh one, with the whole brief
        self.assertIn("The test still fails", self.turns[2][3])
        self.assertIn("7 waiting on air", self.said)
        self.assertEqual([e["lost"] for e in got["log"] if "lost" in e], [{"machine": "air", "why": "the line went"}] * 2)  # a turn may have been billed there

    def test_a_task_whose_machine_is_away_goes_on_at_another_that_answers_and_else_at_the_first_that_does(self):
        lost = fc_turnhost.Lost("the line went")
        self.off = {"air"}
        got = self.go(self.manager("air", "box"), None, lost, None, attempts=2)
        self.assertEqual(([t[0] for t in self.turns], self.turns[2][2], got["status"], got["attempts"], got["machine"]), (["air", "air", "box"], None, "passed", 2, "box"))
        self.assertTrue(self.turns[2][3].startswith(self.turns[0][3]))
        self.assertNotIn("machine", self.go(self.manager("air", "here"), lost, None))  # to this Mac, where it is allowed
        self.turns.clear(); self.off = {"air", "box"}
        with mock.patch.object(fc_proc, "rest", lambda seconds: self.off.discard("box")), mock.patch.dict(os.environ, {"COMPOSE_HOST_WAIT": "20"}):
            self.go(self.manager("air", "box"), lost, None)
        self.assertEqual([t[0] for t in self.turns], ["air", "box"])
        self.assertIn("7 waiting on air and box", self.said)

    def test_any_answer_of_the_machine_starts_the_count_of_lost_connections_again(self):
        lost = [fc_turnhost.Lost("the line went")] * (fc_turnhost.LOSSES - 1)
        for answer in (RuntimeError("x"), subprocess.TimeoutExpired("t", 1), fc_models.RateLimited({"cost": 0.0, "tokens_in": 0, "tokens_out": 0}, "rate-limited")):
            with self.subTest(type(answer).__name__):
                self.assertEqual(self.go(self.manager("air"), *lost, answer, *lost, None)["status"], "passed")

    def test_no_fallback_is_placed_when_no_attempt_is_left_and_a_miss_stays_one(self):
        self.codex_on_an_account()
        with mock.patch.object(fc_config, "FALLBACK_AFTER", 1):
            got = self.go(self.manager("air"), None, None, attempts=1)
            self.assertEqual((got["status"], [e for e in got["log"] if "stop" in e]), ("failed", []))
            got = self.go(self.manager("air"), None, None, attempts=2)
        self.assertIn("m1 missed, and its fallback codex cannot take over: Codex", got["log"][-1]["stop"])
        self.assertEqual((got["model"], fc_retro.kind_of(got)), ("m1", "code"))

    def test_an_attempt_over_the_size_limit_does_not_hide_that_no_machine_answers(self):
        self.off = {"air"}
        with mock.patch.object(fc_implement.fc_gate, "branch_budget", return_value=(fc_config.MAX_DIFF_LINES + 1, [], [])), mock.patch.dict(os.environ, {"COMPOSE_HOST_WAIT": "0"}):
            got = self.go(self.manager("air"), None, fc_turnhost.Lost("the line went"))
        self.assertRegex(got["log"][-1].get("stop", ""), "^air did not answer")
        self.assertEqual((got["attempts"], got["model"], [e for e in got["log"] if "fallback" in e or "error" in e]), (1, "m1", []))

    def test_edits_a_cut_turn_left_do_not_hide_that_its_fallback_never_ran(self):
        self.codex_on_an_account()
        git = lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, " M a.js" if cmd[:2] == ["git", "status"] else "", "")
        limited = fc_models.RateLimited({"cost": 0.0, "tokens_in": 0, "tokens_out": 0}, "rate-limited")
        for end, why in ((limited, "rate-limited"), (subprocess.TimeoutExpired("t", 1), "timed out")):
            with self.subTest(why), mock.patch.object(fc_core, "sh", git), mock.patch.object(fc_config, "FALLBACK_AFTER", 1), \
                    mock.patch.object(fc_implement, "run_test", lambda meta, wt: subprocess.CompletedProcess("t", 1, "", "")):
                got = self.go(self.manager("air"), end)
                self.assertTrue(any(e.get("cut_short") for e in got["log"]))  # the edits were tested
                self.assertIn(f"m1 {why}", got["log"][-1].get("stop", "")); self.assertIn("its fallback codex cannot take over: Codex", got["log"][-1].get("stop", ""))
                self.assertEqual((got["model"], [e for e in got["log"] if "fallback" in e]), ("m1", []))

    def test_a_machine_that_never_comes_back_ends_its_task_alone(self):
        for reachable, turns in ((False, 1), (True, fc_turnhost.LOSSES)):
            with self.subTest(reachable=reachable), mock.patch.object(fc_vhost, "reachable", return_value=reachable), mock.patch.dict(os.environ, {"COMPOSE_HOST_WAIT": "0"}):
                self.turns.clear()
                got = self.go(self.manager("air"), *[fc_turnhost.Lost("the line went")] * 9)
                self.assertEqual((got["status"], got["attempts"], len(self.turns)), ("failed", 0, turns))
                self.assertIn("air", got["log"][-1]["stop"])

    def test_a_pause_and_a_stop_end_the_wait_at_once(self):
        self.addCleanup(fc_proc.resume_task, "7"); self.addCleanup(fc_proc.STOP.clear)
        for end in (lambda: fc_proc.pause_task("7"), fc_proc.STOP.set):
            ending = threading.Timer(0.3, end)
            def unreachable(host):
                if not ending.is_alive(): ending.start()
                return False
            began = time.monotonic()
            with mock.patch.object(fc_vhost, "reachable", unreachable), mock.patch.dict(os.environ, {"COMPOSE_HOST_POLL": "15", "COMPOSE_HOST_WAIT": "15"}), \
                    contextlib.suppress(fc_proc.Stopped):
                got = self.go(self.manager("air"), fc_turnhost.Lost("the line went"))
                self.assertEqual((got["status"], got["machine"]), ("paused", "air"))
            ending.join()
            self.assertLess(time.monotonic() - began, 10)
            fc_proc.resume_task("7")


class Ready(Host):
    def problem(self, *models, workspace="work"):
        return fc_turnhost.problem("air", models or [MODEL], workspace)

    def test_a_machine_that_can_build_has_no_problem_and_one_that_cannot_says_what_is_missing(self):
        self.assertIsNone(self.problem())
        self.assertFalse((self.host / "pi.jsonl").exists())  # no agent was started to find out
        self.assertIn("no workspace named other", self.problem(workspace="other"))
        self.assertIn("Codex is not installed", self.problem(MODEL, "codex"))
        said = "echo 'Logged in' ; exit 0"
        for answer, words in ((said, None), ("echo 'Not logged in' >&2; exit 1", "Codex is not signed in"), ("echo boom >&2; exit 1", "Codex did not say")):
            tool(self.bin / "codex", f'#!/bin/sh\n[ "$*" = "login status" ] || exit 9\n{answer}\n')
            self.assertIn(words, self.problem("codex")) if words else self.assertIsNone(self.problem("codex"))
        (self.host / ".compose" / "auth.json").write_text("{}")
        self.assertIn("no OpenRouter key", self.problem())
        self.config([])
        self.assertIn("air cannot build", self.problem())

    def test_a_compose_that_does_not_know_the_question_is_too_old_whatever_it_exits_with(self):
        for body in ("echo 'usage: compose hostrun e2e' >&2; exit 1", "echo ready; exit 0"):
            tool(self.bin / "compose", f"#!/bin/sh\n{body}\n")
            self.assertIn("too old", self.problem())
        (self.bin / "compose").unlink()
        self.assertIn("compose is not installed", self.problem())
        (self.host / "down").touch()
        self.assertIn("does not answer", self.problem())


if __name__ == "__main__":
    unittest.main()
