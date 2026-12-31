import hermetic  # first: no test sees the real home
import contextlib, io, json, os, sys, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_core, fc_cost, fc_history, fc_limits, fc_repos, fc_spend, fc_usage  # noqa: E402

DAY = time.strftime("%Y-%m-%d")
NOON, BEFORE = DAY + " 12:00:00", "2020-01-01 12:00:00"
ALL_PROJECTS, ROWS = fc_core.all_projects, fc_cost.rows  # the real ones, which setUp stands in for
PAID = "openrouter/paid-x"
NOTHING = {"input": 0, "cache_created": 0, "cache_read": 0, "output": 0}


def tokens(n):
    return {**NOTHING, "input": n}


def mate(role, started, sums, today=None, model="claude-x", used=None):
    """A teammate row of fc_cost.rows: `sums` None for one with no session log."""
    return {"name": role, "role": role, "model": model, "started_at": started, **(sums or dict.fromkeys(NOTHING)), "day": today, "used": used, "logged": bool(sums)}


def said(model, **usage):
    """One assistant line of a session log, written now."""
    at = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    return json.dumps({"type": "assistant", "timestamp": at, "message": {"id": str(usage), "model": model, "usage": usage}}) + "\n"


def line(project, kind, at=NOON, **fields):
    """A line of the history; OpenRouter billed it unless `fields` say otherwise."""
    who = {"task": {"model": PAID}, "verify-end": {"rounds": 1, "outcome": "pass"}}.get(kind, {})
    return {"at": at, "project": project, "kind": kind, **who, **fields}


class Usage(unittest.TestCase):
    SEAT = {"session": "w1:p1", "herdr": "s", "since": "10:00", "conversation": {"agent": "claude", "value": "ab-1"}}

    def setUp(self):
        self.repo = Path(tempfile.mkdtemp()).resolve()
        self.projects, self.lines, self.mates = {}, [], {}
        for target, name, stand_in in (
                (fc_core, "all_projects", lambda repo, damaged: self.projects),
                (fc_history, "read", lambda repo, project, last: self.lines),
                (fc_history, "main_repo", str),
                (fc_cost, "rows", lambda proj, day, since: self.mates.get(proj.name, [])),
                (fc_repos, "repo_name", lambda repo: "acme/app"),
                (fc_repos, "paths", lambda: {"acme/app": str(self.repo)})):
            p = mock.patch.object(target, name, stand_in)
            p.start()
            self.addCleanup(p.stop)
        price = mock.patch.dict(fc_cost.fc_config.PRICES, {"claude-x": (1.0, 1.0), PAID: (2.0, 2.0), "other-x": (2.0, 2.0)})
        price.start()
        self.addCleanup(price.stop)

    def project(self, name, tasks=(), results=None, cache=None):
        proj = self.repo / name
        (proj / "results").mkdir(parents=True)
        (proj / "results" / "tasks.json").write_text(cache or json.dumps({"feature": {"title": "Title of " + name}, "tasks": [{"id": t} for t in tasks]}))
        for tid, r in (results or {}).items():
            (proj / "results" / f"{tid}.json").write_text(json.dumps(r))
        self.projects[name] = (self.repo, proj)

    def work(self):
        return {w["project"]: w for w in fc_usage.work(self.repo, "key", DAY, [])}

    def test_history_lines_and_result_files_are_each_counted_once(self):
        self.project("a", ["001", "002"], {"001": {"cost": 2, "model": PAID}, "002": {"cost": 4, "reference_cost": 0, "model": PAID}})
        self.lines = [line("a", "task", task="001", cost=1, reference_cost=10), line("a", "task", task="001", cost=2),
                      line("a", "task", BEFORE, task="003", cost=8), line("a", "verify-end", reference_cost=5)]
        a = self.work()["a"]
        self.assertEqual((a["repo"], a["title"], a["worktree"]), ("acme/app", "Title of a", str(self.repo)))
        self.assertEqual(a["today"]["kinds"], [{"kind": "build", "real": 3, "list": 10}, {"kind": "verify", "real": 0, "list": 5}])
        self.assertEqual((a["total"]["real"], a["total"]["list"]), (15, 15))  # 002 from its file, 003 from yesterday

    def test_a_run_adds_only_what_it_cost_beyond_its_tasks(self):
        self.project("a")
        start, task, end = ("run-start", "task", "run-end")
        noon = fc_core.report_time(NOON)
        self.lines = [line("a", start, DAY + " 01:00:00"), line("a", task, DAY + " 01:10:00", cost=1, reference_cost=2), line("a", end, DAY + " 01:20:00", cost=1, reference_cost=2, seconds=1200),
                      line("a", start, BEFORE), line("a", task, BEFORE, cost=1, reference_cost=5), line("a", end, cost=4, reference_cost=3, seconds=noon - fc_core.report_time(BEFORE)),
                      line("a", start, DAY + " 13:00:00"), line("a", end, DAY + " 13:10:00", seconds=600)]  # interrupted
        a = self.work()["a"]
        self.assertEqual((a["total"]["real"], a["total"]["list"], a["today"]["real"], a["today"]["list"]), (5, 7, 4, 2))

    def test_only_what_openrouter_billed_is_paid_and_all_of_it_is_work(self):
        self.project("a", ["009"], {"009": {"cost": 32, "model": "pi:openai-codex/gpt-6"}})
        both = {"openrouter": {"cost": 3.0}, "openai-codex": {"cost": 5.0}}
        run = lambda **end: [line("a", "run-start", BEFORE), line("a", "task", BEFORE, task="001", cost=1), line("a", "task", BEFORE, task="002", cost=4, model="pi:openai-codex/gpt-6"),
                             line("a", "run-end", cost=8, seconds=fc_core.report_time(NOON) - fc_core.report_time(BEFORE), **end)]
        for name, lines, want in (
                ("a run on two providers", run(providers=both), (2, 3, 0, 3)),  # 1 the day before, the rest of its bill on the day it ended, and all 3 of its extra dollars as work
                ("a run that does not say", run(providers={"openrouter": {}, "openai-codex": {}}), (0, 1, 1, 3)),
                ("a task that does not say", [line("a", "task", cost=2, model=None)], (0, 0, 1, 2)),
                ("a verify on two providers", [line("a", "verify-end", cost=8, providers=both)], (3, 3, 0, 8))):
            with self.subTest(name):
                self.lines, self.mates["a"] = lines, []
                a = self.work()["a"]
                self.assertEqual((a["today"]["real"], a["total"]["real"], a["total"]["uncounted"], round(a["used"]["today"] * fc_cost.UNIT, 4)), want)
        self.lines, self.mates["a"] = [], [mate("builder", BEFORE, tokens(3_000_000), tokens(1_000_000), model="other-x", used=7)]
        a = self.work()["a"]
        self.assertEqual((a["total"]["real"], a["today"]["uncounted"], a["total"]["uncounted"], a["used"]["today"]), (0, 1, 1, 7))

    def test_a_bad_record_costs_only_itself(self):
        self.project("a", ["002", "003"], {"002": [1], "003": {"cost": 2, "model": PAID}})
        self.lines = [line("a", "task", None, cost=1), line("a", "task", cost="x", reference_cost=3)]
        a = self.work()["a"]
        self.assertEqual((a["total"]["real"], a["total"]["list"], a["today"]["real"], a["today"]["list"]), (3, 3, 0, 3))

    def test_a_teammate_is_split_by_day_and_one_without_a_log_is_uncounted(self):
        self.project("a")
        self.mates["a"] = [mate("planner", BEFORE, tokens(3_000_000), tokens(1_000_000)), mate("fix-3", NOON, None),
                           mate("tests-1", BEFORE, None), mate("lead", NOON, tokens(5), tokens(5), model="unpriced"),
                           mate("builder", NOON, tokens(1_000_000), tokens(1_000_000), model=PAID)]
        a = self.work()["a"]
        self.assertEqual((a["today"]["real"], a["today"]["list"], a["today"]["uncounted"]), (2, 1, 2))
        self.assertEqual((a["total"]["real"], a["total"]["list"], a["total"]["uncounted"]), (2, 3, 3))

    def test_kinds_add_up_to_their_entry_after_rounding(self):
        self.project("a")
        self.lines = [line("a", k, cost=0.00006, reference_cost=0.00006) for k in ("task", "verify-end")]
        got = self.work()["a"]["total"]
        self.assertEqual([got["real"], got["list"]], [0.0002, 0.0002])

    def test_a_gone_folder_is_listed_and_a_damaged_project_is_left_out(self):
        self.project("damaged", cache="{")
        self.project("idle")
        self.lines = [line("gone", "task", cost=1), line("damaged", "task", cost=1)]
        with contextlib.redirect_stderr(io.StringIO()) as err:
            got = self.work()
        self.assertEqual(list(got), ["gone"])
        self.assertEqual(err.getvalue(), "compose usage: damaged could not be read and is not counted\n")
        checkouts = [(self.repo / w, "main") for w in ("one", "two")]  # a slug in two has its verify.json read
        for wt, _ in checkouts:
            for slug, text in (("broken", "{"), ("fine", "{}")):
                (wt / ".compose" / slug).mkdir(parents=True)
                (wt / ".compose" / slug / "verify.json").write_text(text)
        self.lines = [line("broken", "task", cost=1), line("fine", "task", cost=1)]
        with mock.patch.object(fc_core, "all_projects", ALL_PROJECTS), mock.patch.object(fc_core, "worktree_branches", lambda repo: checkouts), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(list(self.work()), ["fine"])
        self.assertEqual(err.getvalue(), "compose usage: broken could not be read and is not counted\n")
        self.assertEqual((got["gone"]["worktree"], got["gone"]["title"]), (None, "gone"))

    def test_what_a_cleaned_folder_held_stays_in_the_totals_and_an_unkept_one_is_partial(self):
        self.project("a", ["001", "002"], {"manager": self.SEAT, "002": {"cost": 4, "model": PAID}, "001": {"cost": 3, "model": "pi:openai-codex/gpt-6", "log": [
            {"usage": {"cost": 1}, "fallback": {"from": PAID, "to": "pi:openai-codex/gpt-6"}}, {"usage": {"cost": 2}}]}})
        self.lines = [line("a", "task", task="001", cost=3), line("a", "verify-end", BEFORE, cost=1, rounds=2)]
        self.mates["a"] = [mate("planner", BEFORE, tokens(3_000_000), tokens(1_000_000), used=5), mate("fix-3", NOON, None)]
        stood, proj = self.work()["a"], self.projects["a"][1]
        figures = lambda entry: [entry[k] for k in ("today", "total", "used", "manager")]
        with mock.patch.object(fc_history, "path", lambda: self.repo / "history.jsonl"):
            fc_history.record(proj, self.repo, "clean", folder=fc_spend.folder_share(proj, self.repo), manager=fc_usage.fc_herdr.driver(proj))
        del self.projects["a"]
        self.assertEqual((stood["partial"], self.work()["a"]["partial"]), (False, True))  # cleaned by an older compose: only its lines are left
        self.assertEqual((stood["manager"], self.work()["a"]["manager"]), ({k: self.SEAT[k] for k in ("session", "herdr", "conversation")}, None))
        self.lines.append(json.loads((self.repo / "history.jsonl").read_text()))
        a = self.work()["a"]
        self.assertEqual((figures(a), a["partial"]), (figures(stood), False))
        self.lines[-1]["at"] = BEFORE  # another day: the totals stay, the day's do not
        a = self.work()["a"]
        self.assertEqual((a["total"], a["today"]["list"], a["used"]["uncounted"]), (stood["total"], 0, 0))
        self.lines.append(line("a", "task", cost=1))  # a project of the same name, whose folder went without a clean
        self.assertTrue(self.work()["a"]["partial"])

    def test_work_names_the_asked_manager_whose_conversation_drove_it(self):
        self.project("a", results={"manager": self.SEAT})
        self.project("b", results={"manager": {"session": "w1:p1"}})
        self.lines = [line(p, "task", cost=1) for p in "abc"]
        keys = lambda *asked: {w["project"]: w["manager"] and w["manager"].get("key") for w in self.run_usage(True, None, managers=[fc_usage.manager(t) for t in asked])["work"]}
        self.assertEqual(keys("s/p=claude:ab-1"), {"a": "s/p", "b": None, "c": None})
        self.assertEqual(keys("s/q=claude:new", "s/q=claude:/logs/ab-1.jsonl")["a"], "s/q")  # one it held before a /clear, by its log
        self.assertEqual(keys("s/p=codex:ab-1", "s/p=claude:other")["a"], None)

    def test_kind(self):
        for role, kind in {"orchestrator": "lead", "planner-9": "plan", "design-003": "design", "tests-1": "test", "builder": "other",
                           "fix-3": "build", "groundwork2": "build", "repro": "build", "research": "plan", "review-2": "review",
                           "ht5-setup": "verify", "toolsmith": "other", "architect": "plan"}.items():
            with self.subTest(role):
                self.assertEqual(fc_spend.kind({"role": role}), kind)

    def test_used_adds_a_teammate_a_task_and_a_runs_own_calls_of_today(self):
        self.project("a")
        self.lines = [line("a", "run-start"), line("a", "task", cost=4e-6, reference_cost=8e-6), line("a", "run-end", seconds=0, cost=8e-6, reference_cost=8e-6),
                      line("a", "verify-end", reference_cost=2e-5), line("a", "task", BEFORE, cost=1)]
        self.mates["a"] = [mate("orchestrator", BEFORE, tokens(9), used=100, model="unpriced"), mate("builder", NOON, None),
                           mate("tests-1", BEFORE, None), mate("planner", BEFORE, tokens(9)), mate("designer", NOON, tokens(9), used=0),
                           mate("fix-2", NOON, None, used=7)]  # its own log is gone, an earlier one of its name is not
        a = self.work()["a"]
        self.assertEqual(a["used"], {"today": 116, "uncounted": 3, "kinds": [
            {"kind": "lead", "used": 100}, {"kind": "build", "used": 11}, {"kind": "verify", "used": 5}]})
        self.lines, self.mates["a"] = [], [mate("builder", NOON, None)]
        self.assertEqual(self.work()["a"]["used"], {"today": 0, "uncounted": 1, "kinds": []})

    def crew(self, name, *sessions, started=NOON):
        """A teammate of project "p" with one log per (model, usage) session, each begun by the line that names its brief, oldest first."""
        crew = self.repo / "p" / "results" / "crew"
        crew.mkdir(parents=True, exist_ok=True)
        (crew / (name + ".json")).write_text(json.dumps({"name": name, "role": "orchestrator", "cwd": "/w", "started_at": started}))
        logs = fc_cost.fc_sessions.log_dir("/w")
        logs.mkdir(parents=True, exist_ok=True)
        first = {"type": "user", "timestamp": "2099-01-01T00:00:00.000Z", "message": {"content": f"Read {crew / name}.brief.md"}}
        for n, (model, usage) in enumerate(sessions):
            log = logs / f"{name}-{n}.jsonl"
            log.write_text(json.dumps(first) + "\n" + said(model, **usage))
            os.utime(log, (time.time() - 9 + n,) * 2)

    def test_a_restarted_teammate_has_used_all_its_sessions_of_the_day(self):
        self.crew("lead", ("claude-opus-9-9", {"input_tokens": 1000}), ("claude-opus-9-9", {"input_tokens": 10}))
        row = ROWS(self.repo / "p", day=DAY)[0]
        self.assertEqual((row["used"], row["input"], row["day"]["input"]), (1010, 10, 10))  # the rest stays the newest session's
        self.assertNotIn("used", ROWS(self.repo / "p")[0])
        self.crew("lead", ("unheard-of", {"input_tokens": 1000}), ("claude-opus-9-9", {"input_tokens": 10}))
        fc_cost.fc_sessions._cache.clear()
        for f in (Path.home() / ".compose" / "usage").glob("*"):
            f.unlink()
        row = ROWS(self.repo / "p", day=DAY)[0]
        self.assertEqual((row["used"], row["logged"]), (None, True))

    def test_a_project_made_again_after_its_clean_counts_only_its_own_sessions(self):
        self.project("p")
        self.crew("lead", ("claude-opus-9-9", {"input_tokens": 1000}), ("claude-opus-9-9", {"input_tokens": 10}))
        old = fc_cost.fc_sessions.log_dir("/w") / "lead-0.jsonl"
        old.write_text(old.read_text().replace("2099-01-01", "2020-01-02"))
        self.lines = [line("p", "clean", BEFORE, folder={})]
        with mock.patch.object(fc_cost, "rows", ROWS):
            self.assertEqual(self.work()["p"]["used"]["today"], 1010)
            self.lines = [line("p", "clean", folder={"used": {"kinds": {"lead": [1000]}, "uncounted": 0}})]
            self.assertEqual(self.work()["p"]["used"]["today"], 1010)  # the first session is in the line alone

    def test_a_damaged_teammate_log_costs_only_its_teammate(self):
        self.project("p")
        self.crew("lead", ("claude-opus-9-9", {"input_tokens": 10}))
        self.crew("old", ("claude-opus-9-9", {"input_tokens": "many"}), started=BEFORE)
        self.crew("bent", ("claude-opus-9-9", {"input_tokens": 5}))
        bent = fc_cost.fc_sessions.log_dir("/w") / "bent-0.jsonl"
        first, rest = bent.read_bytes().split(b"\n", 1)
        bent.write_bytes(b"\n".join((b"[1]", first, b"\xff", rest)))  # a line that is no object, then one that is no text
        with mock.patch.object(fc_cost, "rows", ROWS):
            used = self.work()["p"]["used"]
        self.assertEqual((used["today"], used["uncounted"]), (15, 1))
        self.assertRaises(TypeError, ROWS, self.repo / "p")  # without a day nothing changes

    def test_a_manager_is_counted_by_the_id_of_its_claude_conversation(self):
        logs = Path.home() / ".claude" / "projects" / "-somewhere"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "ab_1-2.jsonl").write_text(said("claude-opus-9-9", output_tokens=2))
        asked = ["w1:p1=claude:ab_1-2", "a:b=claude:/x=y:z/ab_1-2.jsonl", "c=codex:ab_1-2", "d=claude:gone", "e=claude:ab_1-?", "f=claude:"]
        got = self.run_usage(True, None, managers=[fc_usage.manager(t) for t in asked])["managers"]
        self.assertEqual(got, [{"key": k, "used": u} for k, u in (("w1:p1", 10), ("a:b", 10), ("c", None), ("d", None), ("e", None), ("f", None))])
        for bad in ("claude:ab", "k=ab"):
            with self.assertRaises(fc_usage.argparse.ArgumentTypeError):
                fc_usage.manager(bad)

    def test_folders_add_their_repositories_and_each_counts_once(self):
        other = Path(tempfile.mkdtemp()).resolve()
        self.lines = [line("a", "task", cost=1)]
        where = {"/in/recorded": self.repo, "/in/other": other, "/also/other": other}
        with mock.patch.object(fc_core, "checkout", lambda f: f in where and SimpleNamespace(main=where[f]) or None), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            got = self.run_usage(True, None, repos=[*where, "/in/no/repository"])
        self.assertEqual((len(got["work"]), got["left_out"], err.getvalue()), (2, [], ""))
        self.assertNotIn("managers", got)

    def test_the_json_lists_what_was_left_out_without_the_errors_text(self):
        self.project("damaged", cache="{")
        self.lines = [line("fine", "task", cost=1)]
        def checkout(folder):
            raise ValueError("a secret")
        with mock.patch.object(fc_core, "checkout", checkout), contextlib.redirect_stderr(io.StringIO()):
            got = self.run_usage(True, None, repos=["/in/broken"])
        why = "could not be read and is not counted"
        self.assertEqual([w["project"] for w in got["work"]], ["fine"])
        self.assertEqual(got["left_out"], [{"asked": str(self.repo), "project": "damaged", "repo": "acme/app", "why": why},
                                           {"asked": "/in/broken", "project": None, "repo": "broken", "why": why}])

    def run_usage(self, as_json, limits, repos=None, managers=None, ended=None):
        """What the command printed; `ended` is the exit code it must end with, None when it returns."""
        with mock.patch.object(fc_limits, "read", limits or (lambda: {"subscriptions": [], "openrouter": None})), contextlib.redirect_stdout(io.StringIO()) as out, \
                self.assertRaises(SystemExit) if ended else contextlib.nullcontext() as stop:
            fc_usage.cmd_usage(SimpleNamespace(json=as_json, repos=repos, manager=managers))
        self.assertEqual(stop and stop.exception.code, ended)
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def test_the_command_prints_what_it_has_when_the_other_half_fails(self):
        self.project("small")
        self.project("big")
        self.lines = [line("small", "task", cost=1), line("big", "task", reference_cost=3)]
        got = self.run_usage(True, mock.Mock(side_effect=RuntimeError))
        self.assertEqual((got["day"], got["subscriptions"], got["account"]["openrouter"]), (DAY, [], None))
        self.assertEqual([w["project"] for w in got["work"]], ["big", "small"])
        said = {"program": "claude", "plan": "max", "as_of": None, "windows": [{"minutes": 300, "only": None, "used": 59, "resets_at": None}]}
        limits = lambda: {"subscriptions": [said], "openrouter": None}
        self.assertEqual(self.run_usage(False, limits), "claude max  5h 59% used\ntoday  paid $1.00  covered $3.00\n")
        with mock.patch.object(fc_repos, "paths", side_effect=OSError), contextlib.redirect_stderr(io.StringIO()) as err:
            got = self.run_usage(True, limits, ended=1)
        self.assertIn("the spend could not be read", err.getvalue())
        self.assertEqual((got["subscriptions"], got["work"], [x["asked"] for x in got["left_out"]]), ([said], [], [None]))


if __name__ == "__main__":
    unittest.main()
