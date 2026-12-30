import hermetic  # first: no test sees the real home
import io, json, os, subprocess, sys, tempfile, unittest, urllib.error, urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import fc_auth, fc_config, fc_key, fc_signin, fc_steprun, fc_steps
import oauth_kit

KEY = "made-up-Zq7Xw2Kf9Lp4Rt6"
OLD = "stored-before"
CLI = str(Path(__file__).resolve().parents[1] / "bin" / "compose")
VIEWER = {"data": {"viewer": {"id": "u"}}}
OFFLINE, QUOTING = urllib.error.URLError("offline"), ValueError(f"Invalid header value b'{KEY}'")


class Reply(io.BytesIO):
    """What an opener returns for `status` and a body."""
    def __init__(self, status, body):
        super().__init__(json.dumps(body).encode())
        self.status = self.code = status


class Key(unittest.TestCase):
    maxDiff = None
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.auth, self.env = self.tmp / "auth.json", self.tmp / "framelink" / ".env"
        self.requests = []
        (self.tmp / "config.json").write_text('{"workspace": "acme", "workspaces": {"acme": {}}}')
        for p in (mock.patch.object(fc_config, "CONFIG_PATH", self.tmp / "config.json"), mock.patch.object(fc_config, "AUTH_PATH", self.auth),
                  mock.patch.object(fc_steps, "FRAMELINK_ENV", self.env), mock.patch.object(fc_signin, "_allowed", return_value=True),
                  mock.patch.dict(os.environ, {"PATH": f"{self.tmp}:{os.environ['PATH']}"})):
            p.start()
            self.addCleanup(p.stop)
        self.claude()

    def claude(self, adds=True):
        """A claude whose `mcp add` works, or not; self.added() is what it was asked."""
        works = """echo '{"mcpServers": {"framelink-figma": {}}}' > "$HOME/.claude.json" """
        (self.tmp / "claude").write_text(f'#!/bin/sh\necho "$*" >> "$HOME/asked"\n{works if adds else "echo no >&2; exit 1"}\n')
        (self.tmp / "claude").chmod(0o755)

    def added(self):
        asked = Path.home() / "asked"
        return len(asked.read_text().splitlines()) if asked.exists() else 0

    def hold(self):
        """A key of each kind stored before."""
        self.env.parent.mkdir(exist_ok=True)
        self.env.write_text(f"OTHER=1\nFIGMA_API_KEY={OLD}\n")
        self.auth.write_text(json.dumps({"workspaces": {ws: {"openrouter": OLD, "linear": OLD} for ws in ("default", "acme")}}))

    def stored(self):
        spaces = json.loads(self.auth.read_text())["workspaces"]
        self.assertEqual(spaces["default"], {"openrouter": OLD, "linear": OLD})
        other, figma = self.env.read_text().splitlines()
        self.assertEqual(other, "OTHER=1")
        return {**spaces["acme"], "figma": figma.partition("=")[2]}

    def run_key(self, *kind, answer=None, typed=KEY.encode(), tty=False):
        """(exit code, the last line of stderr) of the command, its service giving `answer`: (status, body) or an exception."""
        def opened(opener, req, data=None, timeout=None):
            self.requests.append(req)
            if isinstance(answer, Exception):
                raise answer
            if answer[0] >= 400:
                raise urllib.error.HTTPError(req.full_url, answer[0], "no", {}, Reply(*answer))
            return Reply(*answer)
        stdin, out, err, code = io.TextIOWrapper(io.BytesIO(typed)), io.StringIO(), io.StringIO(), 0
        stdin.isatty = lambda: tty
        with mock.patch.object(urllib.request.OpenerDirector, "open", opened), mock.patch.object(sys, "stdin", stdin), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                fc_key.cmd_key(SimpleNamespace(kind=list(kind)))
            except SystemExit as e:
                code = 1 if isinstance(e.code, str) else e.code
                print(e.code, file=err)  # as the interpreter does
        self.no_key_in(out.getvalue() + err.getvalue())
        return code, err.getvalue().splitlines()[-1]

    def no_key_in(self, text):
        self.assertEqual([KEY[i:i + 6] for i in range(len(KEY) - 5) if KEY[i:i + 6] in text], [])

    def test_only_a_key_that_works_is_saved_and_one_sentence_says_how_it_went(self):
        saved, saved_token = "Saved. The key works.", "Saved. The token works."
        away = "{} turned this {} away. Nothing was saved."
        silent = "{} did not answer, so nothing was saved. Try again in a moment."
        no_scope = "This token may not read files. Make one that may read file content. Nothing was saved."
        for kind, answer, code, sentence in (
                ("openrouter", (200, {"data": {"limit_remaining": None}}), 0, saved),
                ("openrouter", (200, {"data": {"limit_remaining": 0}}), 0, "Saved. The key works, but it has no credit left."),
                ("openrouter", (401, {}), 1, away.format("OpenRouter", "key")),
                ("openrouter", (500, {}), 1, silent.format("OpenRouter")),
                ("openrouter", (200, {}), 1, silent.format("OpenRouter")),  # it says nothing of the key
                ("openrouter", OFFLINE, 1, silent.format("OpenRouter")),
                ("openrouter", QUOTING, 1, silent.format("OpenRouter")),
                ("openrouter", RuntimeError(KEY), 1, silent.format("OpenRouter")),
                ("linear", (200, VIEWER), 0, saved),
                ("linear", (401, {}), 1, away.format("Linear", "key")),
                ("linear", (400, {"errors": [{"extensions": {"code": "AUTHENTICATION_ERROR"}}]}), 1, away.format("Linear", "key")),
                ("linear", (400, {"errors": [{"extensions": {"code": "RATELIMITED"}}]}), 1, silent.format("Linear")),
                ("linear", (200, {"data": None, "errors": [{"extensions": {"code": "AUTHENTICATION_ERROR"}}]}), 1, away.format("Linear", "key")),
                ("linear", (200, {"data": None, "errors": [{"message": "broken"}]}), 1, silent.format("Linear")),
                ("linear", OFFLINE, 1, silent.format("Linear")),
                ("figma", (404, {"status": 404, "err": "Not found"}), 0, saved_token),
                ("figma", (200, {}), 0, saved_token),
                ("figma", (403, {"status": 403, "err": "Invalid token"}), 1, away.format("Figma", "token")),
                ("figma", (401, {}), 1, away.format("Figma", "token")),
                ("figma", (403, {"message": "Invalid Scope(s)"}), 1, no_scope),
                ("figma", (429, {}), 1, silent.format("Figma")),
                ("figma", OFFLINE, 1, silent.format("Figma")),
                ("figma", QUOTING, 1, silent.format("Figma"))):
            with self.subTest(kind, answer=answer):
                self.hold()
                self.assertEqual(self.run_key(kind, answer=answer), (code, sentence))
                self.assertEqual(self.stored(), {**dict.fromkeys(("openrouter", "linear", "figma"), OLD), **({} if code else {kind: KEY})})
        sent = {r.host: dict(r.header_items()) for r in self.requests}
        self.assertEqual((sent["openrouter.ai"]["Authorization"], sent["api.linear.app"]["Authorization"], sent["api.figma.com"]["X-figma-token"]), (f"Bearer {KEY}", KEY, KEY))
        for r in self.requests:
            self.no_key_in(r.full_url + ("" if r.host == "api.figma.com" else str(r.headers)))  # what is in r.headers goes along on a redirect; Figma's call follows none

    def test_a_key_saved_over_a_sign_in_says_which_key_is_left_and_is_no_sign_in_itself(self):
        left = ' The key the sign-in made, named "Compose (acme)" unless you changed that, still exists at OpenRouter: delete it at openrouter.ai/settings/keys.'
        for old, status, credit, sentence, signed_in in (
                (OLD, 200, None, "Saved. The key works." + left, None), (OLD, 200, 0, "Saved. The key works, but it has no credit left." + left, None),
                (KEY, 200, None, "Saved. The key works.", None),  # the sign-in's own key, pasted: none is left
                (OLD, 401, None, "OpenRouter turned this key away. Nothing was saved.", "acme")):
            with self.subTest(old=old, status=status, credit=credit):
                auth = {"workspaces": {"acme": {"openrouter": old}}}
                fc_auth.mark_browser(auth, "acme", "openrouter")
                fc_auth.write_auth(self.auth, auth)
                self.assertEqual(self.run_key("openrouter", answer=(status, {"data": {"limit_remaining": credit}}))[1], sentence)
                now = fc_auth.read_auth(self.auth)
                self.assertEqual((fc_auth.browser_key(now, "acme", "openrouter"), "openrouter" in now["oauth"]["acme"]), (signed_in, bool(signed_in)))

    def test_what_is_no_key_is_refused_without_a_call_and_only_its_ends_are_trimmed(self):
        for typed in (b"", b" \n", KEY.encode() + b"\nOTHER=2", KEY.encode() + b" x", KEY.encode() + b"\r\nX: y", KEY.encode() + b"\x00", "clé-Zq7".encode(), b"\xff\xfe", b"k" * 4097):
            for kind, word in (("openrouter", "key"), ("figma", "token")):
                with self.subTest(typed=typed[:40], kind=kind):
                    self.hold()
                    self.assertEqual(self.run_key(kind, typed=typed), (1, f"That does not look like a {word}. Copy it again. Nothing was saved."))
                    self.assertEqual(self.stored()[kind], OLD)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.run_key("openrouter", typed=f" {KEY} \r\n".encode(), answer=(200, {"data": {"label": "x"}}))[0], 0)
        self.assertEqual(self.stored()["openrouter"], KEY)

    def test_a_terminal_and_a_key_given_as_an_argument_are_refused(self):
        self.assertEqual(self.run_key("linear", tty=True)[0], 1)
        for args in ((), (KEY,), ("figma", KEY), ("figma", "--token", KEY)):
            self.assertEqual(self.run_key(*args), (1, "usage: compose key openrouter|linear|figma, with the key on stdin"))
        self.assertEqual((self.requests, self.auth.exists(), self.env.exists()), ([], False, False))

    def test_framelink_is_added_with_the_figma_token_when_it_is_missing(self):
        works = (404, {})
        self.run_key("openrouter", answer=(200, {"data": {"label": "x"}}))
        self.run_key("figma", answer=(403, {}))
        self.assertEqual(self.added(), 0)
        self.claude(adds=False)
        self.assertEqual(self.run_key("figma", answer=works), (0, "The token works and is saved, but Claude Code could not add Framelink, which reads the files."))
        self.assertEqual((self.env.read_text(), self.added()), (f"FIGMA_API_KEY={KEY}\n", 1))
        self.claude()
        for _ in range(2):  # the second time it is there
            self.assertEqual(self.run_key("figma", answer=works), (0, "Saved. The token works."))
        self.assertEqual(self.added(), 2)
        self.no_key_in((Path.home() / "asked").read_text())

    def test_a_framelink_step_that_breaks_or_hangs_ends_in_its_sentence(self):
        failed = (0, "The token works and is saved, but Claude Code could not add Framelink, which reads the files.")  # the token is saved: 1 would read as a refusal
        with mock.patch.object(fc_steprun.fc_proc, "run", side_effect=subprocess.TimeoutExpired("claude", 60)) as run:
            self.assertEqual(self.run_key("figma", answer=(404, {})), failed)
        self.assertEqual(run.call_args.kwargs["timeout"], 60)
        (Path.home() / ".claude.json").write_text("[]")
        self.assertEqual(self.run_key("figma", answer=(404, {})), failed)
        self.assertEqual(self.env.read_text(), f"FIGMA_API_KEY={KEY}\n")

    def test_a_key_that_cannot_be_stored_is_one_sentence_too(self):
        self.auth.write_text("{damaged")
        code, said = self.run_key("openrouter", answer=(200, {"data": {"label": "x"}}))
        self.assertEqual((code, said.startswith("The key works, but Compose could not save it"), self.auth.read_text()), (1, True, "{damaged"))
        self.assertEqual(self.run_key("figma", answer=(404, {})), (0, "Saved. The token works."))  # it is stored elsewhere

    def test_the_real_command_leaves_the_key_in_the_store_alone(self):
        """In a process of its own, with a workspace whose OpenRouter key is empty: every command that applies the config stops there."""
        home, kit = Path.home(), oauth_kit.Kit()
        self.addCleanup(kit.close)
        kit.live.add(KEY)
        store = home / ".compose"
        store.mkdir()
        (store / "config.json").write_text('{"workspace": "acme", "workspaces": {"acme": {}}}')
        (store / "auth.json").write_text('{"workspaces": {"acme": {"openrouter": ""}}}')
        run = lambda *args: subprocess.run([sys.executable, CLI, "key", *args], input=KEY + "\n", capture_output=True, text=True, cwd=self.tmp,
                                           env={**os.environ, "LINEAR_URL": kit.url + "/graphql"})
        r = run("linear")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", "Saved. The key works.\n"))
        self.assertEqual(json.loads((store / "auth.json").read_text())["workspaces"]["acme"], {"openrouter": "", "linear": KEY})
        self.assertEqual([f.name for d in (home, self.tmp) for f in d.rglob("*") if f.is_file() and KEY.encode() in f.read_bytes()], ["auth.json"])
        for args in (("figma", KEY), ("figma", "--token", KEY), ("--token=" + KEY,)):
            r = run(*args)
            self.assertEqual(r.returncode, 1)
            self.no_key_in(r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
