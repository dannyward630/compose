import hermetic  # first: no test sees the real home
import importlib.machinery, importlib.util, io, json, os, sys, tempfile, unittest
from types import SimpleNamespace
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

_spec = importlib.util.spec_from_loader("fc", importlib.machinery.SourceFileLoader("fc", str(Path(__file__).resolve().parents[1] / "bin" / "compose.py")))
fc = importlib.util.module_from_spec(_spec)
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
_spec.loader.exec_module(fc)

OLD, NEW = "w1:p1", "w1:p2"


class FakeHerdr:
    """The herdr calls the manager seat makes: which panes hold a live agent, their labels, and the prompts sent."""
    def __init__(self, live, labels=None, blocked=()):
        self.live, self.labels, self.blocked, self.prompts = list(live), dict(labels or {}), set(blocked), []

    def __call__(self, *args):
        if args[:2] == ("agent", "list"):
            return {"agents": [{"pane_id": p, "agent_status": "idle", "workspace_id": "w1", "terminal_title_stripped": f"title {p}"} for p in self.live]}
        if args[:2] == ("agent", "prompt"):
            if args[2] in self.blocked:
                return None
            self.prompts.append((args[2], args[3]))
            return {}
        if args[:2] == ("pane", "get"):
            return {"pane": {"label": self.labels.get(args[2])}}
        if args[:2] == ("pane", "list"):
            return {"panes": [{"pane_id": p, "label": l} for p, l in self.labels.items()]}
        if args[:2] == ("pane", "rename"):
            if args[3] == "--clear":
                self.labels.pop(args[2], None)
            else:
                self.labels[args[2]] = args[3]
            return {}


class Seat(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(); self.addCleanup(d.cleanup)
        self.repo = Path(d.name).resolve()
        self.projs = {}
        for name in ("chat-ui", "billing", "docs"):
            p = self.repo / ".compose" / name
            (p / "results").mkdir(parents=True)
            self.projs[name] = (self.repo, p)
        self.herdr = FakeHerdr([OLD, NEW])
        for target, name, new in ((fc.fc_core, "all_projects", lambda repo, damaged=None: self.projs), (fc.fc_herdr, "herdr_env", lambda: True),
                                  (fc.fc_herdr, "herdr", lambda *a, **kw: self.herdr(*a))):
            pa = mock.patch.object(target, name, new); pa.start(); self.addCleanup(pa.stop)

    def proj(self, name):
        return self.projs[name][1]

    def only(self, **env):
        """An environment of `env` alone, but for the test's own home and the switch that keeps a watch off this machine's load and processes."""
        return mock.patch.dict(os.environ, {**{k: os.environ[k] for k in ("HOME", "COMPOSE_NO_LOAD")}, **env}, clear=True)

    def as_session(self, pane, **env):
        return self.only(HERDR_PANE_ID=pane, **env)

    def claim(self, pane, name, takeover=False):
        err = io.StringIO()
        with self.as_session(pane), redirect_stderr(err):
            fc.fc_manager.claim(self.proj(name), takeover, self.repo)
        return err.getvalue()

    def owner(self, name):
        return fc.fc_herdr.herdr_manager_record(self.proj(name)).get("session")

    def seat_factory(self, pane):
        with fc.fc_factorystate.edit(self.repo) as state:
            state["manager_pane"] = pane


class Conversation(Seat):
    """The record names the manager's conversation, so that another agent in its pane is not taken for it."""
    def after(self, cmd, loaded="new", id=None, **env):
        """The conversation each project's record names once the pane's agent, now in conversation `new`, has run `cmd`; `loaded` is the one that loaded the compose skill."""
        seen = self.repo / "skill-seen"
        seen.mkdir(exist_ok=True)
        (seen / f"{loaded}.json").write_text("{}")
        for name, (pane, herdr) in {"chat-ui": (OLD, "personal"), "billing": (OLD, "work"), "docs": (NEW, "personal")}.items():
            (self.proj(name) / "results" / "manager.json").write_text(json.dumps({"session": pane, "since": "10:00", "herdr": herdr, "conversation": {"agent": "claude", "value": "old"}, **({"id": id} if id else {})}))
        self.herdr = lambda *a: {"agent": {"agent_session": {"agent": "claude", "kind": "id", "value": "new"}}}
        with mock.patch.object(fc.fc_hooks, "SKILL_SEEN", seen), self.as_session(OLD, **{"HERDR_SESSION": "personal", "CLAUDE_CODE_SESSION_ID": "new", **env}):
            fc.fc_manager.note_conversation(cmd, self.repo)
        return [fc.fc_herdr.herdr_manager_record(self.proj(n))["conversation"]["value"] for n in ("chat-ui", "billing", "docs")]

    def test_the_managers_next_command_after_a_clear_renews_its_own_projects_alone(self):
        self.assertEqual(self.after("status"), ["new", "old", "old"])  # the second is another herdr session's, the third another pane's

    def test_a_new_session_that_takes_the_project_without_an_id_leaves_none_behind(self):
        ids = ("m" + "1" * 16, "m" + "2" * 16)
        record = {"session": OLD, "since": "10:00", "herdr": "personal", "id": ids[0], "conversation": {"agent": "claude", "value": "old"}}
        for how, env, want in (("command", {}, None), ("command", {"COMPOSE_MANAGER_ID": ids[1]}, ids[1]), ("crew start", {}, None), ("crew start", {"CLAUDE_CODE_SESSION_ID": "old"}, ids[0]), ("hook", {}, ids[0])):
            with self.subTest(how=how, env=env):
                if how == "command": self.after("status", id=ids[0], **env)
                else:
                    (self.proj("chat-ui") / "results" / "manager.json").write_text(json.dumps(record))
                    with self.as_session(OLD, **{"HERDR_SESSION": "personal", "CLAUDE_CODE_SESSION_ID": "new", **env}): fc.fc_fleet.manager_claim(self.proj("chat-ui"), hook=how == "hook")
                self.assertEqual(fc.fc_herdr.herdr_manager_record(self.proj("chat-ui")).get("id"), want)

    def test_a_hook_a_teammate_and_a_nested_agent_renew_nothing(self):
        for cmd, env in (("guard", {}), ("status", {"COMPOSE_ROLE": "crew"}), ("status", {"CLAUDE_CODE_SESSION_ID": "nested"})):
            with self.subTest(cmd=cmd, env=env):
                self.assertEqual(self.after(cmd, **env), ["old"] * 3)

    def test_an_agent_that_never_loaded_the_skill_is_not_the_manager_for_looking(self):
        self.assertEqual(self.after("status", loaded="old"), ["old"] * 3)

    def test_one_damaged_project_stops_no_others_renewal(self):
        damaged = self.repo / ".compose" / "a-damaged"
        (damaged / "results").mkdir(parents=True)
        (damaged / "results" / "manager.json").write_text("[]")
        self.projs = {"a-damaged": (self.repo, damaged), **self.projs}
        self.assertEqual(self.after("status")[0], "new")

    def test_every_command_a_hook_runs_is_known_as_one(self):
        hooks = json.loads((Path(__file__).resolve().parents[1] / "hooks" / "hooks.json").read_text())["hooks"]
        run = {h["command"].split()[-1] for groups in hooks.values() for g in groups for h in g["hooks"]}
        run |= {cmd for row in fc.fc_manager.fc_harness.HARNESSES.values() for *_, cmd in row.get("hooks", ())}
        self.assertLessEqual(run, set(fc.fc_manager.HOOKS))


class StartedAgain(Seat):
    """The manager's conversation goes on in pane NEW, with the id its terminal was opened with, and the pane its records name is gone."""
    ID, SAID = "m" + "1" * 16, {"agent": "claude", "value": "c1"}

    def setUp(self):
        super().setUp()
        self.herdr.live, self.fake, self.asked = [NEW], self.herdr, []
        self.speaks = None  # the conversation herdr says pane NEW holds
        self.herdr = lambda *a: self.asked.append(a[:2]) or ({"agent": {"agent_session": self.speaks}} if a[:2] == ("agent", "get") else self.fake(*a))
        self.link = fc.fc_factorystate.state_path(self.repo)
        self.held_in(self.SAID)

    def held_in(self, conversation):
        """Pane OLD holds two projects and the factory, claimed in `conversation`."""
        for name in ("chat-ui", "billing"):
            self.record(name, conversation=conversation)
        with fc.fc_factorystate.edit(self.repo) as state:
            state.update(manager_pane=OLD, manager_herdr="personal", manager_id=self.ID, manager_conversation=conversation)

    def record(self, name, **over):
        (self.proj(name) / "results" / "manager.json").write_text(json.dumps({"session": OLD, "since": "10:00", "herdr": "personal", "id": self.ID, "conversation": self.SAID, **over}))

    def command(self, cmd="status", **env):
        with self.as_session(NEW, **{"HERDR_SESSION": "personal", "COMPOSE_MANAGER_ID": self.ID, "CLAUDE_CODE_SESSION_ID": "c1", **env}):
            fc.fc_manager.note_conversation(cmd, self.repo)
        return self.owner("chat-ui"), self.asked.count(("agent", "list"))

    def test_its_next_command_moves_all_it_held_and_says_nothing(self):
        self.record("docs", id="m" + "2" * 16)
        crew = self.proj("billing") / "results" / "crew" / "billing-x.json"
        crew.parent.mkdir()
        crew.write_text(json.dumps({"name": "billing-x", "started_by": OLD}))
        kept = [(self.link.with_name("manager-{}-handoff.md"), "mine"), (self.link.with_name("factory-watch-manager-{}.json"), "seen"), (self.proj("billing") / "results" / "watch-manager-{}.base", "last look")]
        for f, text in kept:
            Path(str(f).format("w1-p1")).write_text(text)
        self.assertEqual(self.command(), (NEW, 1))
        self.assertEqual((self.owner("billing"), self.owner("docs")), (NEW, OLD))
        rec = fc.fc_herdr.herdr_manager_record(self.proj("billing"))
        self.assertEqual((rec["herdr"], rec["id"], rec["conversation"]), ("personal", self.ID, self.SAID))
        self.assertEqual(json.loads(crew.read_text())["started_by"], NEW)
        state = fc.fc_factorystate.load_state(self.repo)
        self.assertEqual((state["manager_pane"], state["manager_id"], state["manager_conversation"]), (NEW, self.ID, self.SAID))
        self.assertEqual([Path(str(f).format("w1-p2")).read_text() for f, _ in kept], [text for _, text in kept])
        self.assertEqual((self.fake.labels, self.fake.prompts), ({NEW: "manager: chat-ui, billing"}, []))

    def test_the_seat_stays_where_it_cannot_be_known_to_be_this_managers(self):
        gone, said, no = self.fake, self.SAID, {"CLAUDE_CODE_SESSION_ID": ""}
        pi = {"agent": "pi", "value": "/s/x.jsonl"}
        for why, asks, env, conversation, speaks, self.fake in (
                ("the old pane is alive", 1, {}, said, None, FakeHerdr([OLD, NEW])), ("herdr does not answer", 1, {}, said, None, lambda *a: None),
                ("an empty list", 1, {}, said, None, FakeHerdr([])), ("a list without this pane", 1, {}, said, None, FakeHerdr(["w1:p3"])),
                ("another conversation", 0, {"CLAUDE_CODE_SESSION_ID": "c2"}, said, None, gone), ("another manager's", 0, {"COMPOSE_MANAGER_ID": "m" + "2" * 16}, said, None, gone),
                ("no id", 0, {"COMPOSE_MANAGER_ID": ""}, said, None, gone), ("another herdr session", 0, {"HERDR_SESSION": "work"}, said, None, gone),
                ("a teammate", 0, {"COMPOSE_ROLE": "crew"}, said, None, gone), ("a hook of any agent", 0, {"cmd": "guard"}, said, None, gone),
                ("an unknown conversation", 1, no, said, None, gone), ("a record without one", 0, {}, None, None, gone),
                ("an implementer's pane, which inherits the id", 1, no, said, pi, gone), ("the project's shell tab, which does too", 1, no, said, None, FakeHerdr(["w1:p3"]))):
            with self.subTest(why):
                self.asked.clear()
                self.held_in(conversation)
                self.speaks = speaks
                self.assertEqual(self.command(**env), (OLD, asks))
                self.assertEqual(fc.fc_factorystate.load_state(self.repo)["manager_pane"], OLD)
        self.held_in(pi)
        self.fake, self.speaks = gone, pi
        self.assertEqual(self.command(**no)[0], NEW)  # a program that names no conversation of its own: herdr does

    def handoffs(self, old, new):
        """The handoffs of the old pane and the new one, each written at the time given; the new one's path."""
        files = [self.link.with_name(f"manager-{p}-handoff.md") for p in ("w1-p1", "w1-p2")]
        for f, at in zip(files, (old, new)):
            if at: f.write_text(f"at {at}"); os.utime(f, (at, at))
        return files[1]

    def test_a_newer_handoff_of_the_new_pane_is_kept(self):
        for old, new, want in ((100, 200, "at 200"), (300, 200, "at 300")):
            with self.subTest(want):
                self.held_in(self.SAID)
                mine = self.handoffs(old, new)
                self.assertEqual((self.command()[0], mine.read_text()), (NEW, want))

    def test_a_move_that_was_cut_short_loses_nothing_kept(self):
        mine = self.handoffs(100, None)
        seen = []
        with mock.patch.object(fc.fc_fleet, "manager_claim", side_effect=lambda *a, **k: seen.append(mine.exists())): self.command()  # ended right at the claim
        self.assertEqual((seen[0], self.owner("chat-ui")), (True, OLD))
        self.assertEqual((self.command()[0], mine.read_text()), (NEW, "at 100"))

    def test_the_factorys_files_stay_when_its_seat_was_taken_meanwhile(self):
        edit, theirs = fc.fc_factorystate.edit, self.link.with_name("factory-watch-manager-w1-p1.json")
        theirs.write_text("seen")
        def first(repo):
            with edit(repo) as state: state.update(manager_pane="w1:p3")
            return edit(repo)
        with mock.patch.object(fc.fc_factorystate, "edit", first): self.command()
        self.assertEqual((fc.fc_factorystate.load_state(self.repo)["manager_pane"], theirs.exists()), ("w1:p3", True))

    def test_a_record_that_changed_since_the_pane_was_found_gone_is_left_alone(self):
        with self.as_session(NEW, HERDR_SESSION="personal", COMPOSE_MANAGER_ID=self.ID):
            self.assertIsNone(fc.fc_fleet.manager_claim(self.proj("chat-ui"), gone={"session": OLD}))
        self.assertEqual(self.owner("chat-ui"), OLD)

    def test_the_stop_hook_of_its_first_turn_parks_its_watches(self):
        def parked(session):
            ev = {"session_id": session, "cwd": str(self.repo), "transcript_path": "/none/.claude/projects/x.jsonl"}  # the hook's environment names no conversation
            with self.as_session(NEW, HERDR_SESSION="personal", COMPOSE_MANAGER_ID=self.ID), mock.patch.object(sys, "stdin", io.StringIO(json.dumps(ev))), \
                    mock.patch.object(fc.fc_rewake, "park") as park:
                fc.fc_rewake.cmd_rewake(None)
            return len(park.call_args.args[0]) if park.called else 0
        self.assertEqual((parked("c2"), self.owner("chat-ui")), (0, OLD))
        self.assertEqual((parked("c1"), self.owner("chat-ui")), (3, NEW))  # two projects and the factory
        self.assertEqual(fc.fc_factorystate.load_state(self.repo)["manager_conversation"], self.SAID)


class Takeover(Seat):
    def test_a_takeover_tells_the_old_session_naming_the_new_pane_and_what_moved(self):
        self.claim(OLD, "chat-ui")
        said = self.claim(NEW, "chat-ui", takeover=True)
        self.assertEqual(self.owner("chat-ui"), NEW)
        (pane, text), = self.herdr.prompts
        self.assertEqual(pane, OLD)
        self.assertIn(f"herdr pane {NEW} took over chat-ui", text)
        self.assertIn("You no longer manage it: the hook parks no watch for it any more.", text)
        self.assertNotIn("Stop every", text)  # under herdr the old session runs no watch to stop
        self.assertIn("ask the product owner nothing more", text)
        self.assertEqual(said, f"took over chat-ui from the engineering manager session in herdr pane {OLD}; it was told to stop.\n")

    def test_a_claim_writes_the_managers_id_and_a_takeover_by_a_session_without_one_leaves_none(self):
        first, second = "m" + "1" * 16, "m" + "2" * 16
        got = lambda: fc.fc_herdr.herdr_manager_record(self.proj("chat-ui")).get("id")
        def claim(pane, takeover=False, **env):
            with self.as_session(pane, **env), redirect_stderr(io.StringIO()): fc.fc_fleet.manager_claim(self.proj("chat-ui"), takeover)
            return got()
        self.assertIsNone(claim(OLD, COMPOSE_MANAGER_ID="../x"))
        self.assertEqual(claim(OLD, COMPOSE_MANAGER_ID=first), first)
        self.assertEqual(claim(OLD), first)  # its terminal lost the environment: the record is where it is found again
        self.assertIsNone(claim(NEW, True))
        self.assertEqual(claim(OLD, True, COMPOSE_MANAGER_ID=second), second)

    def test_a_takeover_carries_every_project_the_old_session_held_and_the_factory(self):
        for name in ("chat-ui", "billing"):
            self.claim(OLD, name)
        self.seat_factory(OLD)
        self.claim(NEW, "chat-ui", takeover=True)
        self.assertEqual((self.owner("chat-ui"), self.owner("billing")), (NEW, NEW))
        self.assertEqual(fc.fc_factorystate.load_state(self.repo)["manager_pane"], NEW)
        self.assertEqual(self.herdr.labels, {NEW: "manager: chat-ui, billing"})
        self.assertIn("chat-ui, billing and the factory", self.herdr.prompts[0][1])

    def test_a_takeover_leaves_what_another_session_holds_alone(self):
        self.claim(OLD, "chat-ui")
        self.herdr.live.append("w1:p3")
        self.claim("w1:p3", "docs")
        self.claim(NEW, "chat-ui", takeover=True)
        self.assertEqual(self.owner("docs"), "w1:p3")

    def test_an_old_pane_at_a_question_cannot_be_prompted_and_the_words_say_so(self):
        self.herdr.blocked.add(OLD)
        self.claim(OLD, "chat-ui")
        said = self.claim(NEW, "chat-ui", takeover=True)
        self.assertEqual(self.owner("chat-ui"), NEW)
        self.assertIn("could not be prompted", said)

    def test_without_takeover_a_second_session_is_refused_and_nobody_is_told(self):
        self.claim(OLD, "chat-ui")
        with self.assertRaises(SystemExit):
            self.claim(NEW, "chat-ui")
        self.assertEqual((self.owner("chat-ui"), self.herdr.prompts), (OLD, []))

    def test_a_gone_owner_is_replaced_without_a_prompt(self):
        self.claim(OLD, "chat-ui")
        self.herdr.live = [NEW]
        self.claim(NEW, "chat-ui", takeover=True)
        self.assertEqual((self.owner("chat-ui"), self.herdr.prompts), (NEW, []))


    def test_a_record_that_is_no_object_is_no_record_and_the_next_claim_replaces_it(self):
        f = self.proj("chat-ui") / "results" / "manager.json"
        for text in ("[]", '"w1:p1"', "null"):
            f.write_text(text)
            self.assertEqual(fc.fc_herdr.herdr_manager_record(self.proj("chat-ui")), {}, text)
        self.claim(NEW, "chat-ui")
        self.assertEqual(self.owner("chat-ui"), NEW)


class OwnerLines(Seat):
    def test_the_session_that_lost_the_project_gets_owner_taken_in_a_watch_and_in_now(self):
        self.claim(OLD, "chat-ui")
        self.claim(NEW, "chat-ui", takeover=True)
        with self.as_session(OLD):
            (line,) = fc.fc_manager.owner_lines(self.proj("chat-ui"), watching=True)
            (now,) = fc.fc_manager.owner_lines(self.proj("chat-ui"))
        self.assertTrue(line.startswith(f"event owner=taken project=chat-ui pane={NEW} "), line)
        self.assertEqual(now, line)
        self.assertTrue(fc.fc_watch.URGENT.search(line))

    def test_a_viewer_who_never_held_it_gets_owner_other_only_in_now(self):
        self.claim(OLD, "chat-ui")
        self.herdr.live.append("w1:p3")
        with self.as_session("w1:p3"):
            (line,) = fc.fc_manager.owner_lines(self.proj("chat-ui"))
        self.assertTrue(line.startswith(f"event owner=other pane={OLD} "), line)

    def test_the_holder_a_teammate_and_an_unheld_project_get_nothing(self):
        self.claim(OLD, "chat-ui")
        with self.as_session(OLD):
            self.assertEqual(fc.fc_manager.owner_lines(self.proj("chat-ui"), watching=True), [])
            self.assertEqual(fc.fc_manager.owner_lines(self.proj("docs"), watching=True), [])
        with self.as_session(NEW, COMPOSE_ROLE="orchestrator"):
            self.assertEqual(fc.fc_manager.owner_lines(self.proj("chat-ui"), watching=True), [])

    def test_a_filtered_watch_still_passes_the_line(self):
        line = "event owner=taken project=chat-ui pane=w1:p2 since='x'  (...)"
        self.assertEqual(fc.fc_watch.watch_filter([line], "chat-ui", ["hw-orchestrator"]), [line])


class ParkedWatch(Seat):
    """The old manager's own watch, still parked on the project, wakes with the news instead of sitting there."""
    SNAP = {"tasks": {"001": {"state": "pending", "attempts": 1, "cost": 0.0, "note": "", "linear": "", "title": "t"}}, "agents": {},
            "crew": {}, "run": False, "ended": None, "verify": None, "halt": None, "run_end": 0, "last": [0, ""]}

    def watch(self, pane, snapshot=None, **kw):
        a = SimpleNamespace(repo=str(self.repo), now=False, from_=None, timeout=0.05, interval=0.01, stall=10_000, rewake=False, settle=0, takeover=False)
        a.__dict__.update(kw)
        out = []
        with mock.patch.object(fc.fc_core, "project_dir", return_value=self.proj("chat-ui")), mock.patch.object(fc.fc_watch, "watch_snapshot", snapshot or (lambda *_a, **_k: self.SNAP)), \
                mock.patch("builtins.print", lambda *m, file=None: out.append(" ".join(map(str, m))) if file is None else None), self.as_session(pane):
            try:
                fc.fc_watch.cmd_watch(a)
            except SystemExit as e:
                out.append(f"exit {e.code}")
        return out

    def test_a_watch_that_lost_the_project_ends_with_owner_taken(self):
        self.claim(OLD, "chat-ui")
        self.claim(NEW, "chat-ui", takeover=True)
        out = self.watch(OLD, now=True)
        self.assertTrue(any(l.startswith(f"event owner=taken project=chat-ui pane={NEW}") for l in out), out)

    def test_a_parked_watch_wakes_the_moment_another_session_takes_the_project(self):
        self.claim(OLD, "chat-ui")
        calls = []
        def snapshot(*_a, **_k):
            calls.append(1)
            if len(calls) == 3:  # the product owner takes over from the other pane while this watch is parked
                self.claim(NEW, "chat-ui", takeover=True)
            return self.SNAP
        out = self.watch(OLD, snapshot, timeout=5)
        self.assertEqual(len(out), 1, out)
        self.assertIn(f"event owner=taken project=chat-ui pane={NEW} ", out[0])

    def test_a_watch_takes_the_project_through_the_manager_claim(self):
        self.claim(OLD, "chat-ui")
        self.watch(NEW, takeover=True)
        self.assertEqual((self.owner("chat-ui"), self.herdr.prompts[0][0]), (NEW, OLD))


class AnotherHerdrSession(Seat):
    """The manager sits in pane OLD of the herdr session `work`; this one, `default`, has a pane of that number too."""
    def setUp(self):
        super().setUp()
        self.told, self.alive = [], True
        for name, new in (("herdr_live_in", lambda name, pane: self.alive), ("herdr_in", lambda name, *args: self.told.append((name, *args)) or {})):
            pa = mock.patch.object(fc.fc_herdr, name, new); pa.start(); self.addCleanup(pa.stop)
        for name in ("chat-ui", "billing"):
            (self.proj(name) / "results" / "manager.json").write_text(json.dumps({"session": OLD, "since": "10:00", "herdr": "work"}))
        with self.as_session(OLD, HERDR_SESSION="work"):
            fc.fc_manager.factory_claim(self.repo)

    def test_a_pane_of_the_same_number_is_not_the_manager(self):
        with self.as_session(OLD):
            self.assertFalse(fc.fc_manager.is_manager(self.repo, OLD))
            (line,) = fc.fc_manager.owner_lines(self.proj("chat-ui"))
            self.assertTrue(line.startswith(f"event owner=other pane={OLD} herdr=work "), line)
            seats = fc.fc_manager.seat_lines(self.repo, [self.proj("chat-ui")])
            self.assertEqual(seats[0], f"engineering manager  herdr pane {OLD} in the herdr session work runs chat-ui, the factory")
            self.assertIn("runs nothing here", seats[1])
            self.assertEqual(fc.fc_manager.project_line(self.proj("chat-ui"), {OLD: {}}), f"  manager  herdr pane {OLD} in the herdr session work")
            with self.assertRaises(SystemExit):
                fc.fc_manager.factory_claim(self.repo)
        with self.as_session(OLD, HERDR_SESSION="work"):
            self.assertTrue(fc.fc_manager.is_manager(self.repo, OLD))

    def test_a_takeover_carries_all_it_held_and_tells_it_in_its_own_session(self):
        said = self.claim(OLD, "chat-ui", takeover=True)
        state = fc.fc_factorystate.load_state(self.repo)
        self.assertEqual((state["manager_pane"], state["manager_herdr"]), (OLD, "default"))
        self.assertEqual(self.herdr.prompts, [])
        ((name, *args),) = self.told
        self.assertEqual((name, args[:3]), ("work", ["agent", "prompt", OLD]))
        self.assertIn(f"herdr pane {OLD} of the herdr session default took over chat-ui, billing and the factory", args[3])
        self.assertIn(f"herdr pane {OLD} in the herdr session work; it was told to stop", said)
        with self.as_session(OLD, HERDR_SESSION="work"):
            self.assertFalse(fc.fc_manager.is_manager(self.repo, OLD))
            (line,) = fc.fc_manager.owner_lines(self.proj("chat-ui"))
            self.assertTrue(line.startswith("event owner=taken"), line)

    def test_a_watch_after_a_takeover_waits_for_the_old_managers_to_end(self):
        lock, held, look = fc.fc_watch.watch_lock, [], lambda *_a, **_k: ParkedWatch.SNAP
        def busy(proj, key):  # the old manager's watch holds the file until its next look
            held.append(key)
            return lock(proj, key) if len(held) > 2 else None
        with mock.patch.object(fc.fc_watch, "watch_lock", busy):
            self.assertIn("event timeout", ParkedWatch.watch(self, OLD, look, takeover=True)[0])
            self.assertEqual((held, self.owner("chat-ui")), (["manager-w1-p1"] * 3, OLD))
            held.clear()
            with mock.patch.object(fc.fc_manager, "HANDOVER", 0):  # an old claim: the watch that holds it is this manager's own
                self.assertIn("another compose watch of yours already runs", ParkedWatch.watch(self, OLD, look)[0])
            self.assertEqual(len(held), 1)

    def test_a_factory_seat_taken_during_a_takeover_is_left_to_its_new_holder(self):
        edit = fc.fc_factorystate.edit
        def first(repo):
            with edit(repo) as state:
                state.update(manager_pane="w1:p3", manager_herdr="default")
            return edit(repo)
        with mock.patch.object(fc.fc_factorystate, "edit", first), self.as_session(NEW):
            self.assertFalse(fc.fc_manager.take_factory(self.repo, OLD, "work"))
        self.assertEqual(fc.fc_factorystate.load_state(self.repo)["manager_pane"], "w1:p3")

    def test_a_look_from_the_same_number_leaves_the_managers_events_unseen(self):
        with mock.patch.object(fc.fc_core, "project_dir", return_value=self.proj("chat-ui")), mock.patch.object(fc.fc_watch, "watch_snapshot", return_value=ParkedWatch.SNAP), \
                mock.patch.object(fc.fc_watch, "watch_save") as save, mock.patch("builtins.print"):
            for env, saves in (({}, 0), ({"HERDR_SESSION": "work"}, 1), ({"COMPOSE_ROLE": "orchestrator"}, 2)):  # a teammate's memory is its own
                with self.as_session(OLD, **env):
                    fc.fc_watch.cmd_watch(SimpleNamespace(repo=str(self.repo), now=True, from_=None))
                self.assertEqual(save.call_count, saves)
        with self.as_session(OLD):
            self.assertEqual(fc.fc_watch.watch_scope(self.proj("chat-ui"), {"owner": {"chat-ui-x": OLD}}), ([], ["chat-ui-x"]))

    def test_a_takeover_takes_the_old_managers_unnamed_records_only_when_they_can_be_nobody_elses(self):
        unnamed = {"session": OLD, "since": "09:00"}
        for alone, holder in ((False, unnamed), (True, NEW)):
            for name, rec in (("chat-ui", {**unnamed, "herdr": "work"}), ("billing", unnamed)):
                (self.proj(name) / "results" / "manager.json").write_text(json.dumps(rec))
            with fc.fc_factorystate.edit(self.repo) as state:
                state.update(manager_pane=OLD, manager_herdr=None)
            with self.subTest(alone=alone), mock.patch.object(fc.fc_herdr, "herdr_only_in", return_value=alone):
                self.claim(NEW, "chat-ui", takeover=True)
                rec = fc.fc_herdr.herdr_manager_record(self.proj("billing"))
                self.assertEqual(rec["session"] if alone else rec, holder)
                self.assertEqual(fc.fc_factorystate.load_state(self.repo)["manager_pane"], NEW if alone else OLD)

    def test_the_owner_of_a_factory_seat_without_a_name_fills_it_in(self):
        self.seat_factory(OLD)
        with fc.fc_factorystate.edit(self.repo) as state:
            state["manager_herdr"] = None
        with self.as_session(OLD):
            fc.fc_manager.factory_claim(self.repo)
        self.assertEqual(fc.fc_factorystate.load_state(self.repo)["manager_herdr"], "default")

    def test_a_factory_seat_taken_while_this_claim_judged_the_old_one_is_judged_again(self):
        self.alive, edit = False, fc.fc_factorystate.edit
        def first(repo):
            with edit(repo) as state:
                state.update(manager_pane="w1:p3", manager_herdr="default")
            fc.fc_factorystate.edit = edit
            return edit(repo)
        self.herdr.live.append("w1:p3")
        with mock.patch.object(fc.fc_factorystate, "edit", first), self.as_session(NEW), self.assertRaises(SystemExit):
            fc.fc_manager.factory_claim(self.repo)
        self.assertEqual(fc.fc_factorystate.load_state(self.repo)["manager_pane"], "w1:p3")


class FactorySeat(Seat):
    def claim(self, pane, takeover=False):
        err = io.StringIO()
        with self.as_session(pane), redirect_stderr(err):
            fc.fc_manager.factory_claim(self.repo, takeover)
        return err.getvalue()

    def seat(self):
        return fc.fc_factorystate.load_state(self.repo)["manager_pane"]

    def test_the_seat_keeps_the_id_of_the_manager_that_took_it(self):
        first, second = "m" + "1" * 16, "m" + "2" * 16
        got = lambda: fc.fc_factorystate.load_state(self.repo)["manager_id"]
        for pane, env, takeover, want in ((OLD, {}, False, None), (OLD, {"COMPOSE_MANAGER_ID": first}, False, first), (OLD, {}, False, first), (NEW, {"COMPOSE_MANAGER_ID": second}, True, second), (OLD, {}, True, None)):
            with self.as_session(pane, **env), redirect_stderr(io.StringIO()): fc.fc_manager.factory_claim(self.repo, takeover)
            self.assertEqual(got(), want)
        for conversation, env, want in (("a", {"COMPOSE_MANAGER_ID": first}, first), ("a", {}, first), ("b", {"COMPOSE_MANAGER_ID": first}, first), ("b", {}, first), ("c", {}, None)):  # the last: a new session in the pane
            with self.as_session(OLD, CLAUDE_CODE_SESSION_ID=conversation, **env): fc.fc_manager.factory_claim(self.repo)
            self.assertEqual(got(), want)

    def test_the_first_watcher_takes_the_seat_and_the_same_one_again_changes_nothing(self):
        self.claim(OLD)
        self.claim(OLD)
        self.assertEqual((self.seat(), self.herdr.prompts), (OLD, []))

    def test_a_second_live_session_is_refused_naming_the_first(self):
        self.claim(OLD)
        with self.assertRaises(SystemExit) as e:
            self.claim(NEW)
        self.assertIn(OLD, str(e.exception))
        self.assertIn("--takeover", str(e.exception))
        self.assertEqual(self.seat(), OLD)

    def test_takeover_moves_the_seat_and_tells_the_old_session(self):
        self.claim(OLD)
        said = self.claim(NEW, takeover=True)
        self.assertEqual(self.seat(), NEW)
        (pane, text), = self.herdr.prompts
        self.assertEqual(pane, OLD)
        self.assertIn("took over the factory", text)
        self.assertIn("it was told to stop", said)

    def test_a_seat_whose_pane_is_gone_is_taken_without_a_prompt(self):
        self.claim(OLD)
        self.herdr.live = [NEW]
        self.claim(NEW)
        self.assertEqual((self.seat(), self.herdr.prompts), (NEW, []))

    def test_a_session_with_no_pane_leaves_the_seat_alone(self):
        self.claim(OLD)
        with self.only():
            fc.fc_manager.factory_claim(self.repo, False)
        self.assertEqual(self.seat(), OLD)


class SeatLines(Seat):
    def lines(self, pane):
        with self.as_session(pane):
            return fc.fc_manager.seat_lines(self.repo, [p for _, p in self.projs.values()])

    def test_the_manager_session_sees_where_it_lives_and_what_it_runs(self):
        self.claim(OLD, "chat-ui")
        self.claim(OLD, "billing")
        self.seat_factory(OLD)
        out = self.lines(OLD)
        self.assertEqual(len(out), 2, out)
        self.assertTrue(out[0].startswith(f"engineering manager  herdr pane {OLD} (idle, workspace w1, 'title {OLD}', labelled 'manager: chat-ui, billing') runs chat-ui, billing, the factory"), out[0])
        self.assertTrue(out[0].endswith("<- this session"))
        self.assertTrue(out[1].startswith("engineering manager  none yet for docs"), out[1])

    def test_another_session_is_told_where_the_manager_is_and_how_to_take_over(self):
        self.claim(OLD, "chat-ui")
        out = self.lines(NEW)
        self.assertIn(f"herdr pane {OLD}", out[0])
        self.assertNotIn("this session", out[0])
        self.assertTrue(any(f"this session is herdr pane {NEW} and runs nothing here" in l and "--takeover" in l for l in out), out)

    def test_a_gone_manager_pane_says_so(self):
        self.claim(OLD, "chat-ui")
        self.herdr.live = [NEW]
        self.assertIn("(gone", self.lines(NEW)[0])

    def test_each_project_says_which_session_manages_it(self):
        self.claim(OLD, "chat-ui")
        agents, _ = fc.fc_manager.panes()
        with self.as_session(NEW):
            self.assertEqual(fc.fc_manager.project_line(self.proj("chat-ui"), agents), f"  manager  herdr pane {OLD} (live)")
            self.assertEqual(fc.fc_manager.project_line(self.proj("docs"), agents), "  manager  none yet")
        with self.as_session(OLD):
            self.assertEqual(fc.fc_manager.project_line(self.proj("chat-ui"), agents), f"  manager  herdr pane {OLD} (this session)")
        self.assertEqual(fc.fc_manager.project_line(self.proj("chat-ui"), {}), f"  manager  herdr pane {OLD} (gone)")
        with mock.patch.object(fc.fc_herdr, "herdr_env", lambda: False):
            self.assertEqual(fc.fc_manager.project_line(self.proj("docs"), None), "")


class Recognition(Seat):
    def test_a_pane_that_holds_a_project_is_the_manager(self):
        self.claim(OLD, "chat-ui")
        self.assertEqual([p.name for p in fc.fc_manager.manager_projects(self.repo, OLD)], ["chat-ui"])
        self.assertTrue(fc.fc_manager.is_manager(self.repo, OLD))
        self.assertFalse(fc.fc_manager.is_manager(self.repo, NEW))
        self.assertFalse(fc.fc_manager.is_manager(self.repo, None))

    def test_a_pane_that_started_a_live_planner_is_the_manager_of_that_project(self):
        crew = self.proj("billing") / "results" / "crew"; crew.mkdir(parents=True)
        (crew / "billing-planner.json").write_text(json.dumps({"name": "billing-planner", "role": "planner", "started_by": NEW, "reports_to": "manager"}))
        with mock.patch.object(fc.fc_herdr, "live_agents", return_value=[{"name": "billing-planner", "pane_id": "w1:p5"}]):
            self.assertEqual([p.name for p in fc.fc_manager.manager_projects(self.repo, NEW)], ["billing"])
        with mock.patch.object(fc.fc_herdr, "live_agents", return_value=[]):
            self.assertEqual(fc.fc_manager.manager_projects(self.repo, NEW), [])

    def test_a_project_both_held_and_started_in_counts_once_and_a_bad_record_is_skipped(self):
        self.claim(NEW, "billing")
        crew = self.proj("billing") / "results" / "crew"; crew.mkdir(parents=True)
        (crew / "billing-planner.json").write_text(json.dumps({"name": "billing-planner", "role": "planner", "started_by": NEW}))
        (crew / "broken.json").write_text("{not json")
        (crew / "list.json").write_text("[]")
        with mock.patch.object(fc.fc_herdr, "live_agents", return_value=[{"name": "billing-planner", "pane_id": "w1:p5"}]):
            self.assertEqual([p.name for p in fc.fc_manager.manager_projects(self.repo, NEW)], ["billing"])

    def test_a_crew_record_whose_name_is_not_a_string_is_skipped(self):
        crew = self.proj("billing") / "results" / "crew"; crew.mkdir(parents=True)
        (crew / "odd.json").write_text(json.dumps({"name": ["billing-planner"], "role": "planner", "started_by": NEW}))
        with mock.patch.object(fc.fc_herdr, "live_agents", return_value=[{"name": "billing-planner", "pane_id": "w1:p5"}]):
            self.assertEqual(fc.fc_manager.manager_projects(self.repo, NEW), [])

    def test_the_factory_seat_alone_makes_a_manager(self):
        with fc.fc_factorystate.edit(self.repo) as st: st["manager_pane"] = NEW
        self.assertTrue(fc.fc_manager.holds_factory(self.repo, NEW))
        self.assertTrue(fc.fc_manager.is_manager(self.repo, NEW))

    def test_the_handoff_sits_beside_the_repo_link_named_by_the_pane(self):
        self.assertEqual(fc.fc_manager.manager_handoff(self.repo, "w1Z:p2").name, "manager-w1Z-p2-handoff.md")
        self.assertEqual(fc.fc_manager.manager_handoff(self.repo, "w1Z:p2").parent, fc.fc_core.repo_link(self.repo).parent)


if __name__ == "__main__":
    unittest.main()
