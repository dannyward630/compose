import hermetic  # first: no test sees the real home
import io, os, sys, time, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")] + ["linear_world"]: sys.modules.pop(_m, None)
import fc_auth, fc_labels, fc_linearagent, fc_linearapi, fc_lineargql, fc_linearws, fc_planstate, fc_signin, fc_signlinear
import linear_world
from linear_world import uid


class Doors(unittest.TestCase):
    """Every question is asked through both doors of one made-up workspace, and the answers are the same."""
    def setUp(self):
        self.ask = linear_world.both(self, fc_auth, fc_signin, fc_signlinear, fc_linearagent)

    # ---------- group: teams, people, labels, files, the viewer ----------
    def test_who_is_signed_in(self):
        self.assertEqual(self.ask("{ viewer { id name organization { name } } }")["viewer"]["organization"], {"name": "Acme"})
        self.ask("{ viewer { id name displayName email organization { name urlKey } teams { nodes { key name } } } }")

    def test_teams_their_states_and_labels(self):
        team = linear_world.TEAMS[0]["id"]
        self.ask("query($id: String!) { team(id: $id) { name states { nodes { id name type position } } %s } }" % fc_labels.TEAM_LABELS, {"id": team})
        self.ask('query($id: String!) { team(id: $id) { labels(first: 5, filter: { name: { eqIgnoreCase: "ready" } }) { nodes { id name } } } }', {"id": team})
        self.ask("{ teams(first: 100) { pageInfo { hasNextPage endCursor } nodes { id key name states { nodes { name type position } } } } }")
        with self.assertRaisesRegex(RuntimeError, "Entity not found: Team"):
            self.ask("query($id: String!) { team(id: $id) { name } }", {"id": uid(5, 9)})

    def test_users_by_each_filter(self):
        query = "query($f: UserFilter) { users(first: 5, filter: $f) { nodes { id name displayName email } } }"
        for f in (None, fc_linearapi.user_filter("ANN"), fc_linearws.contains("berg", "name", "displayName", "email")):
            self.ask(query, {"f": f})

    def test_the_viewer_s_teams_are_those_they_are_in(self):
        other = {"id": uid(5, 2), "key": "OPS", "name": "Operations"}
        self.ask.kit.answers["ListTeams"] = lambda a: linear_world._page([linear_world.TEAMS[0], other], a)
        self.ask.kit.answers["ListUsers"] = lambda a: linear_world._page(linear_world.USERS if a["team"]["id"] != other["id"] else [], a)
        got = fc_linearagent.answer(self.ask.path, "acme", "{ viewer { teams { nodes { key } } } }", {}, time.monotonic() + 60)
        self.assertEqual(got["viewer"]["teams"]["nodes"], [{"key": "ENG"}])

    def test_a_new_label_is_answered_with_its_id(self):
        mutation = "mutation($name: String!, $team: String!) { issueLabelCreate(input: {name: $name, teamId: $team}) { success issueLabel { id name } } }"
        self.ask(mutation, {"name": "deep-dive", "team": linear_world.TEAMS[0]["id"]})
        self.ask.kit.answers["CreateIssueLabel"] = {"success": True}  # an answer without the label: it is read back
        got = fc_linearagent.answer(self.ask.path, "acme", mutation, {"name": "ready", "team": linear_world.TEAMS[0]["id"]}, time.monotonic() + 60)
        self.assertEqual(got["issueLabelCreate"]["issueLabel"]["id"], linear_world.LABELS[4]["id"])

    def test_a_planner_says_once_that_a_person_adds_the_planning_state(self):
        issue = {"id": "i", "identifier": "ENG-1", "state": {"name": "Todo", "type": "unstarted"}, "team": {"id": linear_world.TEAMS[0]["id"], "states": {"nodes": []}}}
        gql = lambda query, variables: fc_linearagent.answer(self.ask.path, "acme", query, variables, time.monotonic() + 60)
        with mock.patch.object(fc_planstate.fc_linear, "linear_issue", return_value=issue), mock.patch.object(fc_planstate.fc_linear, "linear_gql", gql), \
                mock.patch.object(sys, "stderr", io.StringIO()) as said:
            self.assertEqual([fc_planstate.linear_planning("ENG-1"), fc_planstate.linear_planning("ENG-1")], [False, False])
        self.assertEqual(said.getvalue(), 'linear ENG-1 not moved to Planning: Add a state named "Planning" to the team Engineering in Linear\'s settings, and Compose will use it.\n')

    def test_a_file_comes_by_a_signed_address_and_a_picture_does_not(self):
        url = "https://uploads.linear.app/a/b"
        self.ask.kit.answers["ReadFile"] = {"downloadUrl": "https://files.example/signed"}
        self.assertEqual(fc_linearagent.signed_address(self.ask.path, "acme", url), "https://files.example/signed")
        self.ask.kit.answers["ReadFile"] = {"content": [{"type": "image", "data": "aGk=", "mimeType": "image/png"}]}
        with self.assertRaisesRegex(RuntimeError, "cannot save it as it is. Open it in Linear: " + url):
            fc_linearagent.signed_address(self.ask.path, "acme", url + "?signature=s")

    def test_a_download_of_a_sign_in_sends_the_token_to_no_host(self):
        opener = mock.Mock()
        opener.open.return_value.__enter__ = lambda _: mock.Mock(read=lambda n: b"PDF", headers=mock.Mock(get_content_type=lambda: "application/pdf"))
        opener.open.return_value.__exit__ = lambda *_: False
        with mock.patch.object(fc_linearapi, "_authorization", return_value="Bearer t"), mock.patch.object(fc_linearapi.fc_config, "LINEAR_KEY", "t"), \
                mock.patch.dict(fc_linearapi.fc_signlinear.TOKENS, {"t": "acme"}), mock.patch.object(fc_linearagent, "signed_address", return_value="https://files.example/x"), \
                mock.patch.object(fc_linearapi.urllib.request, "build_opener", return_value=opener):
            self.assertEqual(fc_linearapi.fetch_upload("https://uploads.linear.app/a/b"), (b"PDF", "application/pdf"))
        sent = opener.open.call_args[0][0]
        self.assertEqual((opener.open.call_count, sent.full_url, sent.headers), (1, "https://files.example/x", {}))

    # ---------- group: reading tickets ----------

    # ---------- group: writing tickets and relations ----------

    # ---------- group: comments, projects, milestones, documents ----------


if __name__ == "__main__":
    unittest.main()
