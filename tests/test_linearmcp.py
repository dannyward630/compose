import hermetic  # first: no test sees the real home
import os, sys, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_linearmcp, fc_signin
import oauth_kit


class Server(unittest.TestCase):
    def setUp(self):
        self.kit, _ = oauth_kit.use(self, fc_signin)
        self.token = self.kit.tokens()[1]["access_token"]
        self.server = fc_linearmcp.Server(self.kit.url + "/mcp", "Bearer " + self.token)

    def trouble(self, do):
        """(status, code) of what `do` raised, whose text holds nothing of a request or a reply."""
        with self.assertRaises(fc_linearmcp.Trouble) as e:
            do()
        self.assertNotRegex(str(e.exception), f"{self.token}|not for|invalid_token")
        self.text = str(e.exception)
        return e.exception.status, e.exception.code

    def test_a_session_from_the_handshake_to_its_end(self):
        for self.kit.stream in (False, True):
            with self.subTest(stream=self.kit.stream):
                self.kit.calls.clear()
                self.assertEqual(self.server.start()["serverInfo"]["name"], "Linear")
                self.assertEqual(self.server.tools(), self.kit.tools[0] + self.kit.tools[1])
                self.server.close()
                self.assertEqual([m for m, _, _ in self.kit.calls], ["initialize", "notifications/initialized", "tools/list", "tools/list", "DELETE"])
                self.assertEqual([(h["Mcp-Session-Id"], h["MCP-Protocol-Version"]) for _, h, _ in self.kit.calls], [(None, None)] + [(self.kit.session, "2025-06-18")] * 4)
                self.assertEqual({h["Accept"] for _, h, _ in self.kit.calls}, {"application/json, text/event-stream"})

    def test_a_cursor_seen_before_ends_the_list(self):
        self.kit.last = {"nextCursor": ""}
        self.server.start()
        self.assertEqual(len(self.server.tools()), 2)

    def test_a_lost_a_late_and_a_long_answer(self):
        self.server.start()
        self.kit.stream, self.kit.cut = True, "tools/list"
        self.assertEqual(self.trouble(self.server.tools), (200, None))
        self.assertIn("the answer was lost", self.text)
        self.kit.cut = None
        for self.kit.stream in (False, True):
            with self.subTest(stream=self.kit.stream), mock.patch.object(fc_linearmcp, "LIMIT", 60):
                self.trouble(self.server.tools)
                self.assertIn("too long", self.text)
            with self.subTest(stream=self.kit.stream), mock.patch.object(fc_linearmcp, "SECONDS", 0.4), mock.patch.object(self.kit, "slow", 0.1):  # each byte in time, the whole not
                self.trouble(self.server.tools)
                self.assertIn("the answer was lost", self.text)

    def test_a_refusal_is_a_status_and_a_code(self):
        self.server.start()
        self.assertEqual(self.trouble(lambda: self.server.request("no/such")), (200, -32601))
        for status in (503, 302):  # the stand-in names another address with it
            self.kit.refuse = {"tools/list": status}
            self.assertEqual(self.trouble(self.server.tools), (status, -32000))
        self.assertEqual(self.kit.count("metadata"), 0)
        self.kit.live.clear()
        self.assertEqual(self.trouble(self.server.start), (401, None))

    def test_only_https_is_spoken(self):
        for url in ("http://mcp.example/mcp", self.kit.url + "0/mcp"):
            with self.assertRaises(ValueError):
                fc_linearmcp.Server(url, "Bearer x")


if __name__ == "__main__":
    unittest.main()
