import hermetic  # first: no test sees the real home
import json, os, pwd, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import fc_accounts, fc_limits

NOW = 1798300000
SOON, ISO = NOW + 600, "2026-12-26T15:56:40.000+00:00"


def claude_says(available=True, **limits):
    return {"type": "control_response", "response": {"subtype": "success", "request_id": "2", "response": {
        "email": "me@example.com", "subscription_type": "max", "rate_limits_available": available, "rate_limits": limits or None}}}


CLAUDE = claude_says(five_hour={"utilization": 59, "resets_at": ISO}, seven_day={"utilization": None, "resets_at": None}, model_scoped=[
    {"display_name": "Opus", "utilization": 34, "resets_at": ISO}, {"display_name": "Haiku", "utilization": None}])
CODEX = {"id": 2, "result": {"accountId": "acc-1", "rateLimits": {"planType": "plus", "secondary": None,
                                                              "primary": {"usedPercent": 7, "windowDurationMins": 300, "resetsAt": SOON}}}}
CODEX_OUT = {"id": 2, "error": {"code": -32600, "message": "sign in, me@example.com"}}
KEY = {"label": "sk-or-v1-abc", "limit": 50.0, "limit_remaining": 12.4, "limit_reset": "monthly"}


def window(minutes, only, used, resets_at=SOON):
    return {"minutes": minutes, "only": only, "used": used, "resets_at": resets_at}


class Replies(unittest.TestCase):
    def test_the_windows_of_each_program(self):
        self.assertEqual(fc_limits.claude(CLAUDE), {"plan": "max", "windows": [window(300, None, 59), window(10080, "Opus", 34)]})
        self.assertEqual(fc_limits.codex(CODEX), {"plan": "plus", "windows": [window(300, None, 7)]})

    def test_an_api_key_an_error_and_a_reply_of_another_shape_name_no_limits(self):
        for reply in (claude_says(available=False), {"response": {"request_id": "2", "subtype": "error", "error": "unknown"}}, {"response": []}):
            self.assertIsNone(fc_limits.claude(reply))
        for reply in (CODEX_OUT, {"id": 2, "result": []}):
            self.assertIsNone(fc_limits.codex(reply))

    def test_a_text_that_could_name_a_person_is_refused(self):
        self.assertEqual([fc_limits.word(x) for x in ("max", "me@example.com", "x" * 41)], ["max", None, None])
        self.assertIsNone(fc_limits.window(10080, "me@example.com", 5, SOON))  # not the window of every model instead


class Read(unittest.TestCase):
    def setUp(self):
        self.replies, self.asked = {"claude": CLAUDE, "codex": CODEX, "key": KEY}, []
        self.file = Path(os.environ["COMPOSE_CONFIG"]).parent / "limits.json"
        for p in (mock.patch.object(fc_limits, "ask", self.ask), mock.patch.object(fc_limits.fc_credit, "key", lambda timeout: self.answer("key")),
                  mock.patch.object(fc_limits, "login_path", lambda env: "/login"),
                  mock.patch.object(fc_limits.shutil, "which", lambda name, path: f"{path}/{name}" if path == "/login" else None),
                  mock.patch.multiple(fc_limits.fc_config, CONFIG_PATH=self.file.with_name("config.json"), AUTH_PATH=self.file.with_name("auth.json"), OPENROUTER_KEY="or-secret", WORKSPACE="work")):
            p.start(); self.addCleanup(p.stop)

    def answer(self, name):
        self.asked.append(name)
        return self.replies[name]

    def ask(self, argv, lines, answer, env, timeout):
        self.env = env
        reply = self.answer(Path(argv[0]).name)
        return reply if reply and answer(reply) else None

    def programs(self, now):
        return {s["program"]: s for s in fc_limits.read(now)["subscriptions"]}

    def test_under_a_manager_the_persons_own_sign_in_is_asked(self):
        with mock.patch.dict(os.environ, {"COMPOSE_MANAGER_ID": "m" + "1" * 16, "CLAUDE_CONFIG_DIR": str(fc_accounts.home("a" + "1" * 16)), "CODEX_HOME": "/me/codex"}):
            fc_limits.read(NOW)
        self.assertEqual((self.env.get("CLAUDE_CONFIG_DIR"), self.env["CODEX_HOME"]), (None, "/me/codex"))

    def test_an_answer_stands_for_five_minutes_and_only_the_contracts_fields_are_kept(self):
        first = fc_limits.read(NOW)
        self.assertEqual([(s["program"], s["as_of"]) for s in first["subscriptions"]], [("claude", None), ("codex", None)])
        self.assertEqual(first["openrouter"], {"limit": 50.0, "remaining": 12.4, "resets": "monthly", "as_of": None})
        self.assertEqual((fc_limits.read(NOW + 299), len(self.asked)), (first, 3))
        kept = json.loads(self.file.read_text())
        self.assertEqual(set(kept["claude"]), {"asked", "answered", "plan", "windows"})
        self.assertEqual(set(kept["openrouter"]["work"]), {"asked", "answered", "limit", "remaining", "resets"})
        fc_limits.read(NOW + 301)
        self.assertEqual(len(self.asked), 6)

    def test_a_failed_ask_keeps_the_last_answer_for_a_day_and_waits_its_five_minutes(self):
        fc_limits.read(NOW)
        offline = {"id": 2, "error": {"code": -32603, "message": "network"}}
        self.replies = {"claude": claude_says(), "codex": offline, "key": None}  # claude's own fetch failed: a plan, and no limits
        later = fc_limits.read(NOW + 700)
        self.assertEqual([s["as_of"] for s in later["subscriptions"]] + [later["openrouter"]["as_of"]], [NOW] * 3)
        self.assertEqual(later["subscriptions"][1]["windows"], [window(300, None, None, None)])  # past its reset
        fc_limits.read(NOW + 900)
        self.assertEqual(len(self.asked), 6)
        self.replies["claude"] = {"type": "control_response", "response": {"request_id": "2", "subtype": "error", "error": "unknown"}}
        self.assertEqual(self.programs(NOW + 1100)["claude"]["as_of"], NOW)
        self.assertEqual(fc_limits.read(NOW + 86401), {"subscriptions": [], "openrouter": None})

    def test_a_sign_in_that_is_gone_is_dropped_at_once(self):
        fc_limits.read(NOW)
        self.replies["codex"] = CODEX_OUT
        self.assertEqual(list(self.programs(NOW + 301)), ["claude"])
        self.assertNotIn("example.com", self.file.read_text())

    def test_another_workspace_or_one_without_a_key_does_not_get_this_ones_credit(self):
        fc_limits.read(NOW)
        self.replies["key"] = None
        for other in ({"WORKSPACE": "home"}, {"OPENROUTER_KEY": None}):
            with mock.patch.multiple(fc_limits.fc_config, **other):
                self.assertIsNone(fc_limits.read(NOW + 1)["openrouter"])

    def test_the_old_keys_credit_is_not_shown_for_a_new_key(self):
        fc_limits.read(NOW)
        self.replies["key"] = None
        auth = self.file.with_name("auth.json")
        auth.touch(); os.utime(auth, (NOW + 10,) * 2)
        self.assertIsNone(fc_limits.read(NOW + 20)["openrouter"])

    def test_what_another_compose_wrote_meanwhile_is_kept_but_for_a_sign_in_that_is_gone(self):
        fc_limits.read(NOW)
        other = self.file.read_text().replace(str(NOW), str(NOW + 401))  # it began after this one
        def meanwhile(name):
            self.file.write_text(other)
            return {"codex": CODEX_OUT}.get(name)
        with mock.patch.object(self, "answer", meanwhile):
            both = fc_limits.read(NOW + 400)
        self.assertEqual([(s["program"], s["as_of"]) for s in both["subscriptions"]], [("claude", None)])
        self.assertNotIn("answered", json.loads(self.file.read_text())["codex"])

    def test_a_damaged_file_counts_as_none(self):
        self.file.parent.mkdir(exist_ok=True)
        for text in ('{"claude": {"as', '[]', '{"claude": {"asked": %d, "answered": %d, "windows": [3]}, "codex": 1, "openrouter": []}' % (NOW, NOW)):
            self.file.write_text(text)
            self.assertEqual(self.programs(NOW + 400)["codex"]["as_of"], None)

    def test_a_program_off_the_path_is_looked_for_on_the_login_shells(self):
        with mock.patch.dict(os.environ, {"PATH": "", "OPENAI_API_KEY": "sk-1", "COMPOSE_ROLE": "x", "USER": ""}):
            fc_limits.read(NOW)
            self.assertEqual(self.env["USER"], pwd.getpwuid(os.getuid()).pw_name)  # without it Claude Code finds no sign-in
            self.assertEqual((self.env["PATH"], {"OPENAI_API_KEY", "COMPOSE_ROLE"} & set(self.env)), ("/login", set()))
            with mock.patch.object(fc_limits, "login_path", lambda env: None):  # a shell that hangs says nothing of what is installed
                self.assertEqual(self.programs(NOW + 301)["codex"]["as_of"], NOW)
            with mock.patch.object(fc_limits, "login_path", lambda env: "/elsewhere"):
                self.assertEqual(self.programs(NOW + 602), {})


class Ask(unittest.TestCase):
    def setUp(self):
        self.end = os.path.join(tempfile.mkdtemp(), "end")  # a child that must be ended waits here for the stand-in for the kill: one that left by itself could be gone before it
        os.mkfifo(self.end)
        self.fd = os.open(self.end, os.O_RDWR); self.addCleanup(os.close, self.fd)

    def ask(self, code, timeout=8):
        with mock.patch.object(fc_limits.fc_proc, "kill_group", side_effect=lambda *a, **kw: os.write(self.fd, b"x")) as kill, mock.patch.object(fc_limits.fc_proc, "watch") as watch:
            said = fc_limits.ask([sys.executable, "-c", code], [{"id": 1}], lambda o: o.get("id") == 1, dict(os.environ), timeout)
        watch.assert_called_once()  # or what it starts in a group of its own is never found
        return said, kill.called

    def test_the_answer_is_found_after_noise_and_the_program_leaves_by_itself(self):
        self.assertEqual(self.ask("import sys\nprint('noise\\n[1]', flush=True)\nprint(sys.stdin.readline(), flush=True)\nsys.stdin.read()"), ({"id": 1}, False))

    def test_a_silent_and_an_endless_program_are_ended_when_the_time_is_up(self):
        wait = f"import select; select.select([open({self.end!r}, 'rb', 0)], [], [], 20)"  # leaves in the end, so a kill that never comes fails here and does not hang
        for code in ("", "import os\ntry:\n  while 1: os.write(1, b'x' * 9999)\nexcept OSError: pass\n"):
            self.assertEqual(self.ask(code + wait, 1.5), (None, True))

    def test_the_login_shells_path_is_read_from_its_marked_line(self):
        said = [b"Welcome back", b"\x1b[0m" + fc_limits.MARK.encode() + b"/a:/b"]
        with mock.patch.object(fc_limits, "talk", lambda argv, data, found, env, timeout, watched: next(filter(None, map(found, said)))):
            self.assertEqual(fc_limits.login_path({}), "/a:/b")


if __name__ == "__main__":
    unittest.main()
