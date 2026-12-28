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
sys.path.insert(0, str(ROOT / "scripts"))
import linear_once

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
        for s in linear_once.SIGNALS:
            self.addCleanup(signal.signal, s, signal.getsignal(s))

    def run_it(self, ended=True):
        """(exit code, what was printed, what the file says). Whatever happened: no secret was shown or written, the sign-in is over (`ended`), and the
        throwaway home was empty and is gone."""
        rmtree, shown, tokens, given = shutil.rmtree, io.StringIO(), [], self.kit.tokens
        def issue():
            tokens.append(given())
            return tokens[-1]
        def remove(path, **kw):
            self.homes.append((path, os.listdir(path)))
            rmtree(path, **kw)
        code = 0
        with redirect_stdout(shown), redirect_stderr(shown), mock.patch.object(shutil, "rmtree", remove), mock.patch.object(self.kit, "tokens", issue), \
                mock.patch.dict(os.environ, {"HOME": self.home, "OPENROUTER_API_KEY": "sk-or-123", "NPM_AUTH": "x"}):
            try:
                linear_tools.main([str(self.file)])
            except SystemExit as e:
                code = 1
                print(e)
            self.assertFalse({"OPENROUTER_API_KEY", "NPM_AUTH"} & set(os.environ))
            [(temp, left)] = self.homes
            self.assertEqual((os.environ["HOME"], left, os.path.exists(temp)), (temp, [], False))
        out = self.file.read_text() if self.file.exists() else ""
        everything = (shown.getvalue() + out).lower()
        self.assertEqual([s for s in [t[k] for _, t in tokens for k in ("access_token", "refresh_token")] + self.of_the_sign_in() if s and s in everything], [])
        self.assertNotIn("traceback", everything)
        if ended:
            self.assertEqual((self.kit.live, self.kit.refreshes), (set(), set()))
        self.assertLessEqual({m for m, _, _ in self.kit.calls}, {*linear_tools.ALLOWED, "DELETE"})
        self.assertEqual([p.name for p in self.file.parent.iterdir()], [self.file.name] if out else [])
        return code, shown.getvalue(), out and json.loads(out)

    def of_the_sign_in(self):
        return [sent[k].lower() for name, sent in self.kit.seen if name == "token" for k in ("code", "code_verifier")] + list(self.kit.clients) + [self.kit.session]

    def answered(self, end, *answer):
        """fc_signin.request, whose answers of the address that ends with `end` are `answer` instead, once the stand-in has done its part."""
        ask = fc_signin.request
        def request(url, **kw):
            out = ask(url, **kw)
            return answer if url.endswith(end) else out
        return mock.patch.object(fc_signin, "request", request)

    def test_the_file_says_what_the_server_gave_and_the_sign_in_is_over(self):
        homes = []
        with mock.patch.object(fc_signin, "open_page", lambda url: (homes.append(os.environ["HOME"]), self.browser(url))):
            code, shown, out = self.run_it()
        self.assertEqual((code, homes), (0, [self.home]))  # a browser that is started must find the person's own profile
        self.assertEqual(shown.splitlines()[1:], [f"Wrote 2 tools to {self.file}.", "Look through the file before you share it: descriptions can name teams or people."])
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        first, second = self.kit.tools[0][0], self.kit.tools[1][0]
        self.assertEqual((out["complete"], out["failed"], out["form"]), (True, None, "2025-06-18"))
        self.assertEqual(out["tools"], [{k: v for k, v in first.items() if k != "icons"}, second])
        requests = out["server"].pop("requests")
        self.assertEqual([r["method"] for r in requests], ["initialize", "notifications/initialized", "tools/list", "tools/list", "tools/list"])
        self.assertEqual([(r["status"], r["content_type"]) for r in requests[::2]], [(200, "application/json"), (200, "application/json"), (400, "application/json")])
        self.assertTrue(all(r["milliseconds"] >= 0 for r in requests))
        newest = out["server"].pop("newest")
        self.assertEqual({k: newest[k] for k in ("taken", "status", "code", "reason")}, {"taken": False, "status": 400, "code": -32022, "reason": "refused"})
        self.assertEqual(requests[-1]["supported_versions"], ["2025-06-18"])
        self.assertEqual(out["server"], {"protocol": "2025-06-18", "name": "Linear", "version": "1.2", "capabilities": [], "session": True, "instructions_length": 8,
                                         "limit_headers": {"x-ratelimit-requests-remaining": "7"}, "dropped_tool_keys": ["icons"], "list_end": "no cursor",
                                         "scope": "read write", "revocation": {"refresh": 200, "access": 200}})

    def test_the_second_page_failing_keeps_the_first(self):
        self.kit.refuse = {"tools/list 2": 429}
        code, shown, out = self.run_it()
        self.assertEqual((code, out["complete"], [t["name"] for t in out["tools"]]), (1, False, ["b_tool"]))
        self.assertEqual(out["failed"], {"method": "tools/list", "status": 429, "code": -32000, "content_type": "application/json", "content_encoding": None, "reason": "refused"})
        self.assertEqual([r["retry_after"] for r in out["server"]["requests"] if "retry_after" in r], ["9"])
        self.assertIn(f"Wrote 1 tools to {self.file}. The list is not complete: tools/list failed (refused, HTTP status 429).", shown)

    def test_the_newest_form_alone_gives_its_whole_list(self):
        self.kit.refuse, self.kit.newest = {"initialize": 400}, True
        code, shown, out = self.run_it()
        self.assertEqual((code, out["complete"], out["form"], [t["name"] for t in out["tools"]]), (0, True, "2026-07-28", ["b_tool", "a_tool"]))
        self.assertEqual((out["failed"]["method"], out["failed"]["status"]), ("initialize", 400))
        self.assertEqual(out["server"]["newest"], {"taken": True, "status": 200, "code": None, "resultType": True, "ttlMs": 5, "cacheScope": "private"})

    def test_the_newest_form_is_tried_once_beside_the_other(self):
        self.kit.newest = self.kit.stream = True
        code, _, out = self.run_it()
        self.assertEqual((code, len(out["tools"]), out["server"]["newest"]["taken"], len(out["server"]["requests"])), (0, 2, True, 5))

    def test_a_signal_ends_it_cleanly(self):
        ask, ignore = fc_signin.request, linear_once.ignore
        raising = lambda sent, then=lambda *a, **kw: None: lambda *a, **kw: (signal.raise_signal(sent), then(*a, **kw))[1]
        late = iter((raising(signal.SIGTERM, ignore),))
        for sent, on, name, does, tools in (
                (signal.SIGTERM, fc_linearmcp.Server, "pages", raising(signal.SIGTERM), 0), (signal.SIGQUIT, fc_signin, "open_page", raising(signal.SIGQUIT), None),
                (signal.SIGINT, linear_once, "revoke", raising(signal.SIGINT, linear_once.revoke), 2),
                ("before the revocation", linear_once, "ignore", lambda: next(late, ignore)(), 2)):
            with self.subTest(sent), mock.patch.object(on, name, does):
                self.homes.clear(); self.file.unlink(missing_ok=True)
                _, shown, out = self.run_it()
                if tools is None:
                    self.assertRegex(shown.splitlines()[-1], "^Stopped, .*already allowed Compose")
                    continue
                self.assertEqual((len(out["tools"]), out["complete"]), (tools, tools == 2))
                self.assertEqual(out["server"]["revocation"], {"refresh": 200, "access": 200})

    def test_a_part_of_the_sign_in_in_an_answer_is_taken_out(self):
        class Echo(dict):  # the stand-in's list of tools as it is when it is asked for
            def keys(s): return ["name", "description"]
            def items(s):
                code, verifier, client, session = self.of_the_sign_in()
                [sent] = [sent for name, sent in self.kit.seen if name == "token"]
                return [("name", "x"), ("description", " and ".join([next(iter(self.kit.live)).upper(), code, sent["code_verifier"][5:40], client, session, "end\n"]))]
        self.kit.tools[1] = [Echo(name="x")]
        code, shown, out = self.run_it()
        self.assertEqual((code, out["tools"][1]["description"]), (0, "BEARER " + "<removed> and " * 5 + "end\n"))
        self.assertIn("5 parts of the sign-in", shown)

    def test_a_revocation_that_failed_is_said(self):
        with self.answered("/revoke", 503, {}):
            code, shown, out = self.run_it()
        self.assertEqual((code, shown.count("by hand in Linear's settings"), out["server"]["revocation"]), (0, 1, {"refresh": 503, "access": 503}))

    def test_a_code_that_was_used_without_a_sign_in_to_show_for_it(self):
        with self.answered("/token", None, {}):
            code, shown, out = self.run_it(ended=False)
        self.assertEqual((code, out, shown.count("by hand in Linear's settings")), (1, "", 1))
        self.homes.clear(); self.kit.live.clear(); self.kit.refreshes.clear()
        self.kit.scope = "read"
        self.assertNotIn("by hand", self.run_it()[1])
        self.homes.clear()
        with self.answered("/revoke", 503, {}):
            self.assertIn("by hand in Linear's settings", self.run_it()[1])

    def test_an_error_nobody_thought_of_shows_no_text_of_it(self):
        with mock.patch.object(fc_linearmcp.Server, "pages", side_effect=TypeError("Bearer abc")):
            code, shown, out = self.run_it()
        self.assertEqual((code, out["failed"]["reason"], "abc" in shown), (1, "TypeError", False))
        self.homes.clear(); self.file.unlink()
        with mock.patch.object(fc_signlinear, "sign_in", side_effect=TypeError("Bearer abc")):
            code, shown, out = self.run_it()
        self.assertEqual((code, out, shown.splitlines()[-1]), (1, "", "This did not work (TypeError), so no file was written."))

    def test_a_file_that_cannot_be_written_in_the_end_is_printed(self):
        with mock.patch.object(linear_once.os, "replace", side_effect=OSError):
            code, shown, out = self.run_it()
        self.assertEqual((code, out), (1, ""))
        self.assertIn('"name": "a_tool"', shown)

    def test_any_other_method_is_refused_before_it_is_sent(self):
        server = linear_once.reader("Bearer x", set(), linear_tools.Tools().allowed, 90)
        for method in ("tools/call", "resources/list"):
            with self.assertRaisesRegex(ValueError, "no such thing"):
                server.request(method, {})
        self.assertEqual(self.kit.calls, [])

    def test_a_file_that_cannot_be_written_is_said_before_anything_is_asked(self):
        """In a process of its own, started as a person does."""
        for args in ([str(self.file.parent / "none" / "x.json")], [str(self.file.parent)], []):
            p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=30)
            self.assertEqual((p.returncode, p.stdout, len(p.stderr.splitlines())), (1, "", 1))


if __name__ == "__main__":
    unittest.main()
