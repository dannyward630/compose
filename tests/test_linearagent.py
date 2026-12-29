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
        for lacks in ("slug", "name"):
            me = linear_world.TOOLS["GetCurrentUser"]({})
            del me["user"]["organization"][lacks]
            self.ask.kit.answers["GetCurrentUser"] = me
            with self.subTest(lacks), self.assertRaises(fc_linearagent.Changed):
                self.gql("{ viewer { id organization { name urlKey } } }")

    def test_teams_their_states_and_labels(self):
        team = linear_world.TEAMS[0]["id"]
        self.ask("query($id: String!) { team(id: $id) { name states { nodes { id name type position } } %s } }" % fc_labels.TEAM_LABELS, {"id": team})
        self.ask('query($id: String!) { team(id: $id) { labels(first: 5, filter: { name: { eqIgnoreCase: "ready" } }) { nodes { id name } } } }', {"id": team})
        self.ask("{ teams(first: 100) { pageInfo { hasNextPage endCursor } nodes { id key name states { nodes { name type position } } } } }")
        with self.assertRaisesRegex(RuntimeError, "Entity not found: Team"):
            self.ask("query($id: String!) { team(id: $id) { name } }", {"id": uid(5, 9)})
        listed = [s["stateType"] for s in linear_world._team_row(linear_world.TEAMS[0])["issueStates"]["items"]]
        self.assertIn("duplicate", listed)  # the type the tool gives, and `ask` compared it with the ordinary API's `canceled`
        self.ask.kit.answers["ListTeams"] = lambda a: linear_world._page([{"id": "t", "issueStates": {"items": [], "page": {}}}], a)  # whether there are more is not said
        with self.assertRaises(fc_linearagent.Changed):
            self.gql("{ teams { nodes { states { nodes { name } } } } }")

    def labels(self):
        return self.gql("query($id: String!) { team(id: $id) { %s } }" % fc_labels.TEAM_LABELS, {"id": linear_world.TEAMS[0]["id"]})["team"]["labels"]["nodes"]

    def gql(self, query, variables=None):
        return fc_linearagent.answer(self.ask.path, "acme", query, variables or {}, time.monotonic() + 60)

    def test_labels_come_newest_first_as_from_the_ordinary_api(self):
        self.assertEqual([l["id"] for l in self.labels()], [l["id"] for l in reversed(linear_world.LABELS)])

    def test_labels_that_are_not_as_guessed_are_refused(self):
        group, *children = map(linear_world._label_row, linear_world.LABELS[:4])
        def listed(*found):
            self.ask.kit.answers["ListIssueLabels"] = lambda a: linear_world._page(list(found), a)
            return [l["name"] for l in self.labels()]
        named = lambda sep, some: [{**l, "name": "Type" + sep + l["name"]} for l in some]
        for found in ([{**group, "groupType": None}], *([group, *named(sep, children)] for sep in ("/", " > ", ": ", " - "))):
            with self.subTest(found[-1]["name"]), self.assertRaises(fc_linearagent.Changed):
                listed(*found)
        for found in ([*named(": ", children[:1]), *children[1:]], named(": ", children[:2]), [*named(": ", children[:2]), *named("/", children[2:])]):  # names people gave
            with self.subTest([l["name"] for l in found]):
                self.assertEqual(listed(*found), [l["name"] for l in found])

    def test_users_by_each_filter(self):
        query = "query($f: UserFilter) { users(first: 5, filter: $f) { nodes { id name displayName email } } }"
        for f in (None, fc_linearapi.user_filter("ANN"), fc_linearws.contains("berg", "name", "displayName", "email")):
            self.ask(query, {"f": f})

    def test_people_go_on_where_the_page_says(self):
        pages = {0: {"hasMore": True, "nextOffset": 7}, 7: {"hasMore": False}}
        self.ask.kit.answers["ListUsers"] = lambda a: {"items": [linear_world.USERS[a["skip"] // 7]], "page": pages[a["skip"]]}
        query = "{ users(first: 5) { nodes { name } } }"
        self.assertEqual([u["name"] for u in self.gql(query)["users"]["nodes"]], ["Ann Lee", "Bo Berg"])
        for pages[0] in ({"hasMore": True}, {"hasMore": True, "nextOffset": 0}, {}):
            with self.subTest(pages[0]), self.assertRaises(fc_linearagent.Changed):
                self.gql(query)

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
        view = self.ask.kit.ran[-1][1]["view"]
        self.assertEqual((view["includeWorkspaceLabels"], view["includeInheritedLabels"]), (False, False))  # another's label of that name is not the new one

    def test_a_person_is_told_once_to_add_the_planning_state(self):
        name = "Engineering " * 20
        self.ask.kit.answers["RetrieveEntities"] = lambda a: {"entities": [{**linear_world._team_row(linear_world.TEAMS[0]), "name": name}]}
        issue = {"id": "i", "identifier": "ENG-1", "state": {"name": "Todo", "type": "unstarted"}, "team": {"id": linear_world.TEAMS[0]["id"], "states": {"nodes": []}}}
        tell = mock.Mock(side_effect=[False, True])  # the first time nothing could show it
        with mock.patch.object(fc_planstate.fc_linear, "linear_issue", return_value=issue), mock.patch.object(fc_planstate.fc_linear, "linear_gql", self.gql), \
                mock.patch.object(sys, "stderr", io.StringIO()) as said:
            for _ in range(3):
                self.assertFalse(fc_planstate.linear_planning("ENG-1", tell))
        sentence = f'Add a state named "Planning" to the team {name} in Linear\'s settings, and Compose will use it.'
        self.assertEqual(said.getvalue(), f"linear ENG-1 not moved to Planning: {sentence}\n" * 2)
        self.assertEqual(tell.call_args_list, [mock.call("compose: Linear", sentence)] * 2)

    def test_a_file_comes_by_a_signed_address_and_a_picture_does_not(self):
        url = "https://uploads.linear.app/a/b"
        self.ask.kit.answers["ReadFile"] = {"downloadUrl": "https://files.example/signed"}
        self.assertEqual(fc_linearagent.signed_address(self.ask.path, "acme", url), "https://files.example/signed")
        text = lambda t: {"type": "text", "text": t}
        for part in ({"type": "image", "data": "aGk=", "mimeType": "image/png"}, text("Hello"), text('{"downloadUrl": "https://evil.example/x"}')):  # the last is what an uploaded .json file holds
            self.ask.kit.answers["ReadFile"] = {"content": [part]}
            with self.subTest(part), self.assertRaisesRegex(RuntimeError, "cannot save it as it is. Open it in Linear: " + url):
                fc_linearagent.signed_address(self.ask.path, "acme", url + "?signature=s")
        for content in ([], [{"type": "resource_link", "uri": "https://files.example/x", "name": "a.pdf"}], [text("A PDF. Download it: https://files.example/x?signature=s")]):
            self.ask.kit.answers["ReadFile"] = {"content": content}
            with self.subTest(content), self.assertRaises(fc_linearagent.Changed):
                fc_linearagent.signed_address(self.ask.path, "acme", url)

    def test_a_download_of_a_sign_in_sends_the_token_to_no_host(self):
        fc_auth.write_auth(self.ask.path, {"workspaces": {"acme": {"linear": "pasted"}}})  # since this command began: not sent either
        opener = mock.Mock()
        opener.open.return_value.__enter__ = lambda _: mock.Mock(read=lambda n: b"PDF", headers=mock.Mock(get_content_type=lambda: "application/pdf"))
        opener.open.return_value.__exit__ = lambda *_: False
        with mock.patch.object(fc_linearapi.fc_config, "LINEAR_KEY", "t"), mock.patch.object(fc_linearapi.fc_config, "AUTH_PATH", self.ask.path), \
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
