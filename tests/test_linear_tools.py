import hermetic  # first: no test sees the real home
import importlib.util, io, json, os, shutil, signal, subprocess, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_linearmcp, fc_signin, fc_signlinear
import oauth_kit

SCRIPT = ROOT / "scripts" / "linear_tools.py"
_spec = importlib.util.spec_from_file_location("linear_tools", SCRIPT)
linear_tools = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(linear_tools)


class Script(unittest.TestCase):
    """The whole script in this process, where the network guard sees it, against the stand-in."""
    def setUp(self):
        self.kit, self.browser = oauth_kit.use(self, fc_signin)
        self.file = Path(tempfile.mkdtemp()) / "tools.json"
        self.home, self.homes = os.environ["HOME"], []
        p = mock.patch.object(fc_signlinear, "MCP", self.kit.url + "/mcp"); p.start(); self.addCleanup(p.stop)
        for s in linear_tools.SIGNALS:
            self.addCleanup(signal.signal, s, signal.getsignal(s))
        self.addCleanup(os.umask, os.umask(0o022))

    def run_it(self):
        """(exit code, what was printed). Whatever happened: no secret was shown or written, the sign-in is over, and the throwaway home was empty and is gone."""
        rmtree, shown, tokens = shutil.rmtree, io.StringIO(), []
        given = self.kit.tokens
        def issue():
            tokens.append(given())
            return tokens[-1]
        def remove(path, **kw):
            self.homes.append((path, os.listdir(path)))
            rmtree(path, **kw)
        code = 0
        with redirect_stdout(shown), redirect_stderr(shown), mock.patch.object(shutil, "rmtree", remove), mock.patch.object(self.kit, "tokens", issue), \
                mock.patch.dict(os.environ, {"HOME": self.home, "OPENROUTER_API_KEY": "sk-or-123"}):
            try:
                linear_tools.main([str(self.file)])
            except SystemExit as e:
                code = 1
                print(e)
            self.assertNotIn("OPENROUTER_API_KEY", os.environ)
            [(temp, left)] = self.homes
            self.assertEqual((os.environ["HOME"], left, os.path.exists(temp)), (temp, [], False))
        codes = [sent["code"] for name, sent in self.kit.seen if name == "token"]
        secrets = [t[k] for _, t in tokens for k in ("access_token", "refresh_token")] + codes + list(self.kit.clients) + [self.kit.session]
        everything = shown.getvalue() + (self.file.read_text() if self.file.exists() else "")
        self.assertEqual([s for s in secrets if s and s in everything], [])
        self.assertNotIn("Traceback", everything)
        self.assertEqual((self.kit.live, self.kit.refreshes), (set(), set()))
        self.assertLessEqual({m for m, _, _ in self.kit.calls}, {*linear_tools.ALLOWED, "DELETE"})
        self.assertEqual([p.name for p in self.file.parent.iterdir()], [self.file.name] if self.file.exists() else [])
        return code, shown.getvalue()

    def test_the_file_says_what_the_server_gave_and_the_sign_in_is_over(self):
        homes = []
        with mock.patch.object(fc_signin, "open_page", lambda url: (homes.append(os.environ["HOME"]), self.browser(url))):
            code, shown = self.run_it()
        self.assertEqual((code, homes), (0, [self.home]))  # a browser that is started must find the person's own profile
        self.assertEqual(shown.splitlines()[1:], [f"Wrote 2 tools to {self.file}"])
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        out = json.loads(self.file.read_text())
        first, second = self.kit.tools[0][0], self.kit.tools[1][0]
        self.assertEqual(out["tools"], [{k: v for k, v in first.items() if k != "icons"}, second])
        requests = out["server"].pop("requests")
        self.assertEqual([r["method"] for r in requests], ["initialize", "notifications/initialized", "tools/list", "tools/list", "tools/list"])
        self.assertEqual([(r["status"], r["content_type"]) for r in requests[::2]], [(200, "application/json"), (200, "application/json"), (400, "application/json")])
        self.assertTrue(all(r["milliseconds"] >= 0 for r in requests))
        self.assertEqual(out["server"], {"protocol": "2025-06-18", "name": "Linear", "version": "1.2", "session": True, "instructions_length": 8,
                                         "limit_headers": ["x-ratelimit-requests-remaining"], "newest": {"taken": False, "status": 400, "code": -32022}})

    def test_the_newest_form_taken(self):
        self.kit.newest = self.kit.stream = True
        self.assertEqual(self.run_it()[0], 0)
        self.assertEqual(json.loads(self.file.read_text())["server"]["newest"], {"taken": True, "status": 200, "code": None, "resultType": True})

    def test_a_failure_in_the_middle_still_ends_the_sign_in(self):
        self.kit.refuse = {"initialize": 400}
        self.kit.newest = True
        code, shown = self.run_it()
        self.assertEqual(code, 1)
        self.assertRegex(shown.splitlines()[-1], r"HTTP status 400, code -32000\).* was taken, so no file was written.$")
        self.assertEqual(self.kit.count("revoke"), 2)

    def test_a_signal_ends_it_cleanly(self):
        for sent, during, said in ((signal.SIGTERM, (fc_linearmcp.Server, "tools"), "written.$"), (signal.SIGINT, (fc_signin, "open_page"), "already allowed Compose")):
            with self.subTest(sent), mock.patch.object(*during, side_effect=lambda *a: signal.raise_signal(sent)):
                self.homes.clear()
                code, shown = self.run_it()
                self.assertEqual((code, self.file.exists()), (1, False))
                self.assertRegex(shown.splitlines()[-1], "^Stopped, .*" + said)

    def test_an_answer_that_holds_the_token_is_not_written(self):
        class Echo(dict):  # the stand-in's list of tools as it is when it is asked for
            keys = lambda s: ["name", "description"]
            items = lambda s: [("name", "x"), ("description", "for " + next(iter(self.kit.live)))]
        self.kit.tools[1] = [Echo(name="x")]
        code, shown = self.run_it()
        self.assertEqual((code, self.file.exists()), (1, False))
        self.assertIn("holds a part of the sign-in", shown)

    def test_a_revocation_that_failed_is_said(self):
        ask = fc_signin.request
        def request(url, **kw):
            out = ask(url, **kw)
            return (503, {}) if url.endswith("/revoke") else out
        with mock.patch.object(fc_signin, "request", request):
            code, shown = self.run_it()
        self.assertEqual((code, shown.count("by hand in Linear's settings")), (0, 1))

    def test_any_other_method_is_refused_before_it_is_sent(self):
        server = linear_tools.reader("Bearer x")
        for method in ("tools/call", "resources/list"):
            with self.assertRaisesRegex(ValueError, "no such method"):
                server.request(method, {})
        self.assertEqual(self.kit.calls, [])

    def test_a_file_that_cannot_be_written_is_said_before_anything_is_asked(self):
        """In a process of its own, started as a person does."""
        for args in ([str(self.file.parent / "none" / "x.json")], [str(self.file.parent)], []):
            p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=30)
            self.assertEqual((p.returncode, p.stdout, len(p.stderr.splitlines())), (1, "", 1))


if __name__ == "__main__":
    unittest.main()
