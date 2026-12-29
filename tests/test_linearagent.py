import hermetic  # first: no test sees the real home
import json, os, sys, time, unittest
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")] + ["linear_world"]: sys.modules.pop(_m, None)
import fc_auth, fc_linearagent, fc_lineargql, fc_signin, fc_signlinear
import linear_world
from linear_world import uid

PROJECT, DOCUMENT = uid(7, 1), uid(8, 1)
READ_DOCUMENT = "query($id: String!) { document(id: $id) { id title content url project { id name } } }"
WRITE_DOCUMENT = "mutation($id: String!, $in: DocumentUpdateInput!) { documentUpdate(id: $id, input: $in) { success } }"
DOCUMENTS = "query($p: String!, $after: String) { project(id: $p) { documents(first: 50, after: $after) { pageInfo { hasNextPage endCursor } nodes { %s } } } }"
SLUG = "a1b2c3d4e5f6"
STAMP = """query($slug: String!) { projects(filter: {slugId: {eq: $slug}}) { nodes { issues(first: 1, orderBy: updatedAt, includeArchived: true) {
  nodes { id updatedAt } } documents(first: 50) { pageInfo { hasNextPage } nodes { id updatedAt } } } } }"""
CREATE = "mutation($in: DocumentCreateInput!) { documentCreate(input: $in) { document { id title url content } } }"


class Doors(unittest.TestCase):
    """Every question is asked through both doors of one made-up workspace, and the answers are the same."""
    def setUp(self):
        self.ask = linear_world.both(self, fc_auth, fc_signin, fc_signlinear, fc_linearagent)

    # ---------- group: teams, people, labels, files, the viewer ----------
    def test_who_is_signed_in(self):
        self.assertEqual(self.ask("{ viewer { id name organization { name } } }")["viewer"]["organization"], {"name": "Acme"})

    # ---------- group: reading tickets ----------

    # ---------- group: writing tickets and relations ----------

    # ---------- group: comments, projects, milestones, documents ----------
    def calls(self, query, variables=None):
        """The answer through both doors, and the tools it took."""
        self.ask.kit.ran.clear()
        return self.ask(query, variables), [tool for tool, _ in self.ask.kit.ran]

    def test_a_project_by_its_slug_its_name_and_its_id(self):
        slug = "query($slug: String!) { projects(filter: {slugId: {eq: $slug}}) { nodes { id name url teams { nodes { id name key } } } } }"
        got, ran = self.calls(slug, {"slug": "a1b2c3d4e5f6"})
        self.assertEqual((got["projects"]["nodes"][0]["teams"]["nodes"][0]["key"], ran), ("ENG", ["RetrieveEntities"]))
        self.assertEqual(self.ask(slug, {"slug": "ffffffffffff"})["projects"]["nodes"], [])
        every = "query($f: ProjectFilter) { projects(first: 100, filter: $f) { pageInfo { hasNextPage endCursor } nodes { id slugId url status { name } teams { nodes { key } } content lead { name } targetDate } } }"
        for wanted, found in ((None, 1), ({"name": {"containsIgnoreCase": "SHO"}}, 1), ({"or": [{"slugId": {"eq": "shop"}}, {"name": {"eqIgnoreCase": "shop"}}]}, 1), ({"or": [{"id": {"eq": uid(7, 9)}}]}, 0)):
            self.assertEqual(len(self.ask(every, {"f": wanted})["projects"]["nodes"]), found)
        self.assertEqual(self.ask("query($id: String!) { project(id: $id) { projectMilestones { nodes { id name targetDate } } } }", {"id": PROJECT})["project"]["projectMilestones"]["nodes"][0]["name"], "Beta")
        self.ask("query($p: String!) { project(id: $p) { name description content } }", {"p": PROJECT})

    def test_what_is_not_there_is_said_as_the_ordinary_api_says_it(self):
        for kind, query in (("Project", DOCUMENTS % "id"), ("Project", "query($p: String!) { project(id: $p) { content } }"), ("Document", "query($p: String!) { document(id: $p) { content } }")):
            for door in (lambda q, v: self.answer(q, v), linear_world.key):
                with self.assertRaisesRegex(RuntimeError, f"^Entity not found: {kind}$"):
                    door(query, {"p": uid(7, 99)})

    def answer(self, query, variables):
        return fc_linearagent.answer(self.ask.path, "acme", query, variables, time.monotonic() + 60)

    def test_titles_cost_a_call_a_page_and_texts_one_for_ten(self):
        for n in range(57):
            linear_world._new_document({"input": {"title": f"Note {n}", "content": f"Text {n}", "projectId": PROJECT}})
        self.assertEqual(self.calls(DOCUMENTS % "id title url", {"p": PROJECT})[1], ["ListDocuments"] * 3)  # two pages, and a last look at the first
        got, ran = self.calls(DOCUMENTS % "id content project { id }", {"p": PROJECT})
        self.assertEqual(ran, ["ListDocuments"] * 3 + ["RetrieveEntities"] * 6)
        self.assertEqual(len(self.answer(DOCUMENTS % "id content project { id }", {"p": PROJECT, "after": None})["project"]["documents"]["nodes"]), 50)
        self.assertTrue(got["project"]["documents"]["pageInfo"]["hasNextPage"])

    def test_a_list_that_moves_between_two_pages_is_read_again(self):
        made = [linear_world._new_document({"input": {"title": f"Note {n}", "content": "", "projectId": PROJECT}}) for n in range(57)]
        listed = self.ask.kit.answers["ListDocuments"]
        for gone in (None, made[0]["document"]):  # one deleted as well leaves the second page where it was
            moved, old = [], linear_world.DOCUMENTS[0]
            old["updatedAt"] = "2026-12-11T08:00:00.000Z"
            def moving(a):
                if a["skip"] and not moved:  # somebody edits a document of the second page after the first was read
                    moved.append(old.update(updatedAt="2026-12-29T09:00:00.000Z"))
                    if gone:
                        linear_world.DOCUMENTS.remove(gone)
                return listed(a)
            self.ask.kit.answers["ListDocuments"] = moving
            first = self.answer(DOCUMENTS % "id", {"p": PROJECT})["project"]["documents"]
            rest = self.answer(DOCUMENTS % "id", {"p": PROJECT, "after": first["pageInfo"]["endCursor"]})["project"]["documents"]
            self.assertEqual({d["id"] for d in first["nodes"] + rest["nodes"]}, {d["id"] for d in linear_world.DOCUMENTS})

    def test_whether_anything_changed_takes_two_calls_and_is_the_same_text_until_it_did(self):
        def stamp():
            got, ran = self.calls(STAMP, {"slug": SLUG})
            return json.dumps(got, sort_keys=True), ran
        first, _ = stamp()
        self.assertIn(uid(9, 7), first)  # the newest one is archived
        listed = self.ask.kit.answers["ListDocuments"]
        self.ask.kit.answers["ListDocuments"] = lambda a: {**(got := listed(a)), "documents": got["documents"][::-1]}
        self.assertEqual(stamp(), (first, ["ListDocuments", "ListIssues"][::-1]))
        linear_world.DOCUMENTS[0]["updatedAt"] = "2026-12-29T09:00:00.000Z"
        self.assertNotEqual(stamp()[0], first)

    def test_a_change_to_the_oldest_of_sixty_documents_is_seen(self):
        for n in range(57):
            linear_world._new_document({"input": {"title": f"Note {n}", "content": "", "projectId": PROJECT}})
        before = self.answer(STAMP, {"slug": SLUG})
        linear_world.DOCUMENTS[0]["updatedAt"] = "2026-12-29T09:00:00.000Z"
        self.assertNotEqual(self.answer(STAMP, {"slug": SLUG}), before)

    def test_what_is_not_as_compose_takes_it_to_be_is_said_and_never_read_as_nothing(self):
        answers, by_slug = self.ask.kit.answers, "query($s: String!) { projects(filter: {slugId: {eq: $s}}) { nodes { id name } } }"
        real = dict(answers)
        def refused(query, variables, error, text, **changed):
            answers.update(real, **changed)
            fc_linearagent._titles.clear()
            with self.assertRaisesRegex(error, text):
                self.answer(query, variables)
        with mock.patch.object(fc_linearagent.fc_linearmcp, "tools", return_value=[{"name": "RetrieveEntities"}]):
            refused(by_slug, {"s": SLUG}, fc_linearagent.Refused, "slugId", RetrieveEntities="Field 'slugId' does not exist on Project")
        refused(DOCUMENTS % "id", {"p": uid(7, 99)}, RuntimeError, "^Entity not found: Project$", ListDocuments={"page": {"hasMore": False}, "documents": []})
        refused(DOCUMENTS % "id", {"p": PROJECT}, fc_linearagent.Changed, "", ListDocuments={"page": {"hasMore": False}, "documents": [{"createdAt": "2026-12-01"}]})
        refused(STAMP, {"slug": SLUG}, fc_linearagent.Changed, "", ListIssues=lambda a: {"issues": real["ListIssues"](a)["issues"][::-1]})
        refused(READ_DOCUMENT, {"id": DOCUMENT}, fc_linearagent.Changed, "",
                RetrieveEntities={"entities": [{"id": DOCUMENT, "title": "", "content": "", "url": "", "parent": {"entityName": "Folder", "id": "1", "name": "F"}}]})
        refused(READ_DOCUMENT, {"id": DOCUMENT}, fc_linearagent.Changed, "", RetrieveEntities={"entities": [{"id": DOCUMENT, "content": "", "url": "", "parent": None}]})
        answers.update(real, RetrieveEntities="Project not found")
        self.assertEqual(self.answer(by_slug, {"s": SLUG})["projects"]["nodes"], [{"id": PROJECT, "name": "Shop"}])  # found in the list
        answers["RetrieveEntities"] = {"entities": [{"id": DOCUMENT, "title": "Empty", "url": "u"}]}
        self.assertEqual(self.answer(READ_DOCUMENT, {"id": DOCUMENT})["document"], {"id": DOCUMENT, "title": "Empty", "url": "u", "content": None, "project": None})

    def test_a_search_goes_through_every_title_once_for_terms_in_a_row(self):
        search = "query($t: String!) { searchDocuments(term: $t, first: 50) { nodes { id title url content createdAt updatedAt project { id name } } } }"
        fc_linearagent._titles.clear()
        got, ran = self.calls(search, {"t": "prd"})
        self.assertEqual(([d["title"] for d in got["searchDocuments"]["nodes"]], ran), (["PRD"], ["ListDocuments", "RetrieveEntities"]))
        self.assertEqual(self.calls(search, {"t": "nothing like it"})[1], [])

    def test_an_edit_is_written_only_over_the_text_that_was_read(self):
        write = lambda text: self.ask(WRITE_DOCUMENT, {"id": DOCUMENT, "in": {"content": text}})
        fc_linearagent._given.clear()
        with self.assertRaisesRegex(RuntimeError, "^The document changed meanwhile, so nothing was written. Read it again and repeat the edit.$"):
            write("never read")
        self.ask(READ_DOCUMENT, {"id": DOCUMENT})
        linear_world.DOCUMENTS[0]["content"] = "a person's text"
        for _ in range(2):  # a refused edit does not count as a read
            with self.assertRaisesRegex(RuntimeError, "nothing was written"):
                write("ours")
        self.assertEqual(linear_world.DOCUMENTS[0]["content"], "a person's text")
        self.ask(READ_DOCUMENT, {"id": DOCUMENT})
        write("ours")
        self.assertEqual(self.ask(READ_DOCUMENT, {"id": DOCUMENT})["document"]["content"], "ours")
        self.assertEqual(self.calls(WRITE_DOCUMENT, {"id": DOCUMENT, "in": {"title": "Plan"}})[1], ["UpdateDocument"])

    def test_a_projects_text_is_written_over_the_text_that_was_read(self):
        write = "mutation($id: String!, $in: ProjectUpdateInput!) { projectUpdate(id: $id, input: $in) { success } }"
        self.ask("query($id: String!) { project(id: $id) { content } }", {"id": PROJECT})
        self.ask(write, {"id": PROJECT, "in": {"content": "ours"}})
        with self.assertRaisesRegex(RuntimeError, "^The project changed meanwhile"):
            self.ask(write, {"id": PROJECT, "in": {"content": "again, from the old text"}})
        with self.assertRaises(fc_lineargql.Unknown):
            self.ask(write, {"id": PROJECT, "in": {"name": "Other"}})

    def test_a_new_document_is_read_back_and_exists_when_that_fails(self):
        new = {"in": {"title": "ENG-1: delivery plan", "content": "text", "projectId": PROJECT}}
        got, ran = self.calls(CREATE, new)
        self.assertEqual((got["documentCreate"]["document"]["content"], ran), ("text", ["CreateDocument", "RetrieveEntities"]))
        self.ask(WRITE_DOCUMENT, {"id": got["documentCreate"]["document"]["id"], "in": {"content": "built on it"}})
        self.ask.kit.answers["CreateDocument"] = {"made": "somehow"}
        with self.assertRaisesRegex(OSError, '^The document "ENG-1: delivery plan" was created in Linear, but it could not be read back: .* Look for it'):
            self.answer(CREATE, new)


if __name__ == "__main__":
    unittest.main()
