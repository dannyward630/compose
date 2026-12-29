import hermetic  # first: no test sees the real home
import json, os, subprocess, sys, time, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")] + ["linear_world"]: sys.modules.pop(_m, None)
import fc_auth, fc_config, fc_init, fc_linearagent, fc_linearapi, fc_linearmcp, fc_lineartools, fc_ready, fc_signin, fc_signlinear
import linear_agent_kit, linear_world

# a whole command in a process of its own, which can reach the stand-ins only; its last line on stderr is what it loaded of the second door
COMMAND = """import sys
def local(event, args):
    if event == "urllib.Request" and not args[0].startswith("http://127.0.0.1:"): raise AssertionError("asked " + args[0])
sys.addaudithook(local)
sys.path.insert(0, sys.argv[1]); url = sys.argv[2]; sys.argv = ["compose", *sys.argv[3:]]
import compose, fc_signin, fc_signlinear
fc_signin.LOCAL, fc_signlinear.MCP = url, url + "/mcp"
try:
    compose.main()
finally:
    print(sorted(set(DOOR) & set(sys.modules)), file=sys.stderr)
"""
DOOR = ["fc_linearagent", "fc_lineardocs", "fc_lineardoor", "fc_linearedits", "fc_lineargql", "fc_linearissues", "fc_linearmcp", "fc_linearstore", "fc_linearteams", "fc_lineartools"]
COMMAND = f"DOOR = {DOOR}\n" + COMMAND


class Fork(unittest.TestCase):
    """fc_linearapi.linear_gql between Linear's ordinary API, for a pasted key, and its server for agents, for a sign-in."""
    def setUp(self):
        self.kit, self.path = linear_agent_kit.use(self, fc_auth, fc_signin, fc_signlinear)
        self.kit.answers = dict(linear_world.TOOLS)
        plain = self.kit.answer
        def answer(name, sent, auth):
            if name != "graphql" or auth not in self.kit.live:
                return plain(name, sent, auth)
            return 200, {"data": linear_world.key(sent["query"], sent["variables"])}
        for p in (mock.patch.object(self.kit, "answer", answer), mock.patch.dict(os.environ, {"LINEAR_URL": self.kit.url + "/graphql"}), mock.patch.object(fc_config, "AUTH_PATH", self.path),
                  mock.patch.object(fc_config, "WORKSPACE", "acme"), mock.patch.object(fc_config, "LINEAR_KEY", None), mock.patch.object(fc_signlinear, "TOKENS", {})):
            p.start(); self.addCleanup(p.stop)
        fc_lineartools.keep(self.path, "acme", at=time.time())  # today's look at the tools is made: test_linear_expected.py has the looks
        self.begin()

    def begin(self):
        """What a command that starts now takes from auth.json."""
        fc_config.LINEAR_KEY = fc_signlinear.token(fc_auth.read_auth(self.path), "acme")

    def paste(self, key, live=True):
        fc_auth.set_key(self.path, "acme", "linear", key)
        self.kit.live |= {key} if live else set()
        self.begin()

    def root(self, name, resolver, operation="query"):
        """The door's resolver of the root field `name`, whatever the groups of the door have there."""
        p = mock.patch.dict(fc_linearagent.ROOTS, {(operation, name): resolver}); p.start(); self.addCleanup(p.stop)

    def sent(self):
        return self.kit.count("graphql"), len(self.kit.calls)

    def test_a_question_gets_one_answer_whichever_door_and_only_that_door_is_asked(self):
        ask = lambda: fc_linearapi.linear_gql("query { viewer { id name organization { name urlKey } } }", {})
        signed_in = ask()
        self.assertEqual(self.sent(), (0, 1))
        self.paste("lin_key")
        self.assertEqual((ask(), self.sent()), (signed_in, (1, 1)))

    def test_a_states_name_is_composes_and_the_call_is_noted(self):
        self.root("issue", lambda door, field: {"id": "x", "state": {"name": "Staged", "type": "started"}})
        fc_linearapi.CALLS.clear()
        with mock.patch.object(fc_config, "LINEAR_STATES", {"Done": "Staged"}):
            got = fc_linearapi.linear_gql("query($id: String!) { issue(id: $id) { state { name type } } }", {"id": "ENG-1"})
        self.assertEqual(got, {"issue": {"state": {"name": "Done", "type": "completed", "team_name": "Staged"}}})
        self.assertEqual(list(fc_linearapi.CALLS), [("query", "issue", "ENG-1")])

    def test_a_thing_linear_does_not_have_is_the_ordinary_apis_error_and_is_explained_without_a_key(self):
        self.root("issue", lambda door, field: None)
        repo = Path(os.environ["HOME"])
        with self.assertRaises(RuntimeError) as e:
            fc_linearapi.linear_gql("query($id: String!) { issue(id: $id) { id } }", {"id": "ENG-9"})
        self.assertEqual(str(e.exception), "Entity not found: Issue")  # the whole text: fc_delivery compares it
        for theirs, why in (("acme", "or in a team the sign-in was not given"), ("other", "the sign-in of workspace 'acme' is for the Linear workspace 'acme'")):
            link = repo / ".compose" / "linear.json"
            link.parent.mkdir(exist_ok=True)
            link.write_text(json.dumps({"project": f"https://linear.app/{theirs}/project/shop-1"}))
            fc_linearapi.CALLS.clear(); fc_linearapi.note_call("query { issue { id } }", {"id": "ENG-9"})
            with self.subTest(theirs), mock.patch.object(fc_linearapi.fc_core, "repo_link", return_value=link):
                said = fc_linearapi.explain(e.exception, repo=repo)
                self.assertIn(why, said)
                self.assertNotIn(" key", said)

    def test_a_write_that_may_have_landed_is_an_oserror_and_every_other_error_is_none(self):
        """What `create` tells apart (fc_linear_cmd), and the kinds the factory and the readers of a board know."""
        self.root("issueCreate", lambda door, field: door.write("PostComment", {"body": "b", "target": {"type": "Issue", "id": linear_world.uid(9, 1)}}), "mutation")
        self.kit.answers["PostComment"] = "Not allowed today."
        for fault, kind, text in (("cut", OSError, "may still have gone through"), (None, RuntimeError, "Not allowed today."), ((429, {"Retry-After": "250"}), fc_linearapi.LinearBusy, "again in about")):
            with self.subTest(fault):
                self.kit.faults = [fault]
                with self.assertRaisesRegex(kind, text) as e:
                    fc_linearapi.linear_gql("mutation { issueCreate(input: {title: \"T\"}) { success } }", {})
                self.assertEqual(isinstance(e.exception, OSError), kind is OSError)
        with mock.patch.object(fc_linearapi, "LINEAR_CALL_SECONDS", 0.2), self.assertRaises(fc_linearapi.LinearNoAnswer):
            self.kit.slow = 0.1
            fc_linearapi.linear_gql("{ viewer { id } }", {})

    def test_no_failure_changes_the_door(self):
        def account():
            state, _, reply = fc_init.check_key("linear")
            return state, fc_ready.account("linear", state, reply)["kind"]
        ask = lambda: fc_linearapi.linear_gql("{ viewer { name } }", {})
        with mock.patch.dict(os.environ):
            os.environ.pop("COMPOSE_NO_PREFLIGHT")
            self.assertEqual(account(), ("ok", "link"))
            self.kit.live.clear()
            self.kit.refresh_answer = (400, {"error": "invalid_grant"})  # lost
            for _ in range(2):
                self.assertRaises(fc_signlinear.SignInNeeded, ask)
            self.assertEqual((account(), self.kit.count("graphql")), (("rejected", "link"), 0))
            self.paste("lin_bad", live=False)  # refused
            asked = len(self.kit.calls)
            self.assertRaises(RuntimeError, ask)
            self.assertEqual((account(), self.sent()), (("rejected", "key"), (2, asked)))
            fc_auth.write_auth(self.path, {"oauth": {"acme": {"linear": {"access": self.kit.tokens()[1]["access_token"]}}}})
            self.begin()
            fc_auth.set_key(self.path, "acme", "linear", "lin_new")  # pasted while the doctor runs: the token it began with still goes to no key's address
            self.assertEqual((account(), self.sent()), (("unchecked", "key"), (2, asked)))
        self.assertEqual(fc_auth.read_auth(self.path)["workspaces"], {"acme": {"linear": "lin_new"}})

    def test_a_whole_command_with_a_key_loads_nothing_of_the_second_door_and_leaves_no_new_file(self):
        self.paste("lin_key")
        home = Path(os.environ["HOME"])
        folder = home / ".compose"
        fc_auth.write_auth(folder / "auth.json", {"workspaces": {"default": {"linear": "lin_key"}}})
        files = lambda: sorted(folder.rglob("*"))
        before = files()
        def run(*args):
            r = subprocess.run([sys.executable, "-c", COMMAND, str(BIN), self.kit.url, *args], capture_output=True, text=True, timeout=60, cwd=home, env={**os.environ, "COMPOSE_NO_PREFLIGHT": ""})
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout, r.stderr.splitlines()[-1]
        self.assertEqual(run("linear", "whoami"), ("Ann Lee (@ann) ann@example.com\nworkspace Acme (acme), compose workspace 'default'\nteam ENG Engineering\n", "[]"))
        self.assertEqual(run("linear", "teams"), ("ENG Engineering\n", "[]"))
        self.assertEqual(self.sent(), (2, 0))
        self.assertEqual(files(), before)
        fc_auth.write_auth(folder / "auth.json", {"oauth": {"default": {"linear": {"access": self.kit.tokens()[1]["access_token"]}}}})
        fc_lineartools.keep(folder / "auth.json", "default", at=time.time())
        code = COMMAND.replace("compose.main()", "import fc_config, fc_linearapi; fc_config.apply_config(); print(fc_linearapi.linear_gql('{ viewer { name } }', {}))")
        r = subprocess.run([sys.executable, "-c", code, str(BIN), self.kit.url], capture_output=True, text=True, timeout=60, cwd=home)
        self.assertEqual((r.stdout, r.stderr.splitlines()[-1]), ("{'viewer': {'name': 'Ann Lee'}}\n", str(DOOR)))  # the look at what is loaded sees it
        self.assertEqual(self.sent(), (2, 1))


if __name__ == "__main__":
    unittest.main()
