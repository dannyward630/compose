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
        self.text, self.reason = str(e.exception), e.exception.reason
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
        self.server.start()
        for self.kit.last, end in (({}, "no cursor"), ({"nextCursor": ""}, "a cursor seen before"), ({"nextCursor": 5}, "a cursor that is no string"), ({"nextCursor": None}, "a null cursor")):
            self.assertEqual((len(self.server.tools()), self.server.end), (2, end))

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

    def test_a_byte_order_mark_a_null_id_and_no_json(self):
        self.server.start()
        for self.kit.stream in (False, True):
            wrap = (lambda text: b"\xef\xbb\xbfdata: " + text + b"\n\n") if self.kit.stream else (lambda text: b"\xef\xbb\xbf" + text)
            with self.subTest(stream=self.kit.stream):
                self.kit.raw = {"x": wrap(b'{"id": %d, "result": {}}' % (self.server.last + 1))}
                self.assertEqual(self.server.request("x"), {})
                self.kit.raw = {"x": wrap(b'{"id": null, "error": {"code": -32700}}')}
                self.assertEqual((self.trouble(lambda: self.server.request("x")), self.reason), ((200, -32700), "error with a null id"))
                self.kit.raw = {"x": b"<html>"}
                self.trouble(lambda: self.server.request("x"))
                self.assertEqual(self.reason, "lost" if self.kit.stream else "not JSON")

    def test_a_handshake_without_a_usable_session_or_version(self):
        self.kit.raw = {"initialize": b'{"id": 1, "result": {"protocolVersion": "1999-01-01"}}'}
        self.trouble(self.server.start)
        self.assertEqual((self.reason, self.server.said["protocolVersion"]), ("unknown version", "1999-01-01"))
        with mock.patch.object(oauth_kit.secrets, "token_hex", return_value=""):
            self.kit.raw = {}
            with self.assertRaises(fc_linearmcp.Trouble):  # the stand-in wants its id; none was sent
                self.server.start()
        self.assertNotIn("Mcp-Session-Id", self.kit.calls[-1][1])

    def test_the_deadline_of_the_whole_use(self):
        self.server.until = 0
        self.trouble(self.server.start)
        self.assertEqual((self.reason, self.kit.calls), ("out of time", []))

    def test_a_tool_is_called_without_a_handshake_and_its_object_is_read(self):
        text = lambda t: {"content": [{"type": "image"}, {"type": "text", "text": t}]}
        for got, value, reason in (({"structuredContent": {"a": 1}, **text('{"b": 1}')}, {"a": 1}, None), (text('{"b": 1}'), {"b": 1}, None), (text("Done."), None, "no object"),
                                   (text("[1]"), None, "no object"), ({"isError": True, "structuredContent": {}}, None, "the tool failed"), ("not for you", None, "refused")):
            with self.subTest(got=got):
                self.kit.tool = lambda name, arguments: got if (name, arguments) == ("X", {"n": 1}) else None
                if reason:
                    self.assertEqual(self.trouble(lambda: self.server.call("X", {"n": 1}))[1], -32602 if reason == "refused" else None)
                    self.assertEqual(self.reason, reason)
                else:
                    self.assertEqual(self.server.call("X", {"n": 1}), value)
        self.assertEqual({m for m, _, _ in self.kit.calls}, {"tools/call"})

    def test_only_https_is_spoken(self):
        for url in ("http://mcp.example/mcp", self.kit.url + "0/mcp"):
            with self.assertRaises(ValueError):
                fc_linearmcp.Server(url, "Bearer x")


if __name__ == "__main__":
    unittest.main()
