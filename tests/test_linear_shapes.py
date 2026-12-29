import hermetic  # first: no test sees the real home
import io, json, os, signal, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
os.environ["HERDR_ENV"] = ""

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bin"), str(ROOT / "scripts")]
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_signin, fc_signlinear
import linear_once, linear_shapes, oauth_kit

ID = "3f2b8c1e-9d47-4e6a-8b15-{:012x}".format
ANN = {"id": ID(1), "entityName": "User", "name": "Ann Zimmerle", "displayName": "annz", "email": "ann@zimmerle.example", "active": True}
WORK = "https://linear.app/zimco/"
TEXT = "Kestrel turbines overheat\n\nAsk <user id=\"x\">annz</user> about the Kestrel turbine contract with Borealis Shipping GmbH.\n<linear-image src=\"q\"/>\n"
STATES = [{"id": ID(20 + i), "name": n, "type": t, "position": 1.5} for i, (n, t) in enumerate((("Simmering", "started"), ("Shelved", "canceled")))]
TEAM = {"id": ID(2), "entityName": "Team", "key": "KZQ", "name": "Kestrel Crew", "issueStates": STATES, "timezone": "Europe/Zagreb"}
LABEL = {"id": ID(3), "name": "Hush-hush", "color": "#aa00cc", "isGroup": False, "parent": {"id": ID(7), "name": "Mirela's group"}}
DOC = {"id": ID(5), "entityName": "Document", "title": "Borealis pricing memo", "content": "We pay 4711 euros.\nNobody may know.", "url": WORK + "document/borealis-pricing-memo-77aa", "slugId": "77aa99bb"}
PROJECT = {"id": ID(4), "entityName": "Project", "name": "Project Nightjar", "content": TEXT, "teams": [TEAM], "url": WORK + "project/nightjar-0b1c", "milestones": [{"id": ID(6), "name": "Handover to Mirela"}],
           "status": "Simmering", "lead": ANN, "slugId": "0b1cnightjar", "description": "For Mirela", "targetDate": "2027-01-31"}


def issue(n):
    return {"id": ID(100 + n), "entityName": "Issue", "identifier": f"KZQ-{n}", "title": f"Kestrel blade {n} cracks", "description": TEXT, "status": "Simmering", "statusType": "started",
            "team": TEAM, "project": {"id": ID(4), "name": "Project Nightjar"}, "labels": [LABEL], "parentIssue": None, "priority": {"value": 2, "label": "High"}, "assignee": ANN,
            "subIssues": {"page": {"offset": 0, "count": 1, "hasMore": False}, "items": [{"id": ID(200 + n), "title": "Call Mirela", "description": "Tell her."}]},
            "relations": [{"type": "Blocked by", "issue": {"identifier": "KZQ-99", "title": "Fire Borealis"}}, {"type": "Mirela's own", "issue": None}, {"type": "related", "issue": None}],
            "comments": [{"id": ID(300 + n), "body": "Ann Zimmerle said no.", "author": ANN, "reactions": {ID(1): "+1", "annz": 3, "Mirela": 1}}] if n == 2 else [],
            "attachments": [{"url": "https://files.borealis.example/secret.pdf", "title": "secret.pdf"}], "url": f"{WORK}issue/KZQ-{n}/kestrel-blade-cracks",
            "updatedAt": "2026-12-20T10:11:12.345Z", "createdAt": "2026-12-19", "archivedAt": None}


DESCRIBED = ("interface Issue {\n  identifier: string;\n  title: string;\n  relations: List<IssueRelation>;\n  attachments: EntityList<Attachment, list>;\n  reactions?: object;\n  body: RichText;\n}\n"
             "For example, Ann Zimmerle sets KZQ to Hush-hush; annz agrees. Write to ann@zimmerle.example.")
GUIDE = "# Filters\nUse $is and $any. A label such as hush-hush is matched by name, as in 'the Kestrel turbine contract with Borealis'."


def leaves(value):
    if isinstance(value, dict):
        return [t for k, v in value.items() for t in [*([k] if k in (ID(1), "annz", "Mirela") else []), *leaves(v)]]
    return [t for v in value for t in leaves(v)] if isinstance(value, list) else [value] if isinstance(value, str) else []


SECRETS = {t.lower() for v in (ANN, TEAM, LABEL, DOC, PROJECT, issue(1), issue(2)) for s in leaves(v) for t in (s, *s.splitlines()) if len(t) >= 3} \
    | {"zimmerle", "kestrel", "mirela", "borealis", "nightjar", "zimco", "kzq", "simmering", "4711", "hush"}
SECRETS -= {"user", "team", "document", "project", "issue", "started", "canceled", "blocked by", "related", "high"}  # Linear's own words


class Shapes(unittest.TestCase):
    """The whole script in this process, against a stand-in with a workspace full of names."""
    def setUp(self):
        self.kit, self.browser = oauth_kit.use(self, fc_signin)
        self.kit.newest, self.kit.tool, self.asked, self.text, self.over = True, self.answer, [], False, {}
        self.file = Path(tempfile.mkdtemp()) / "shapes.json"
        for p in (mock.patch.object(fc_signlinear, "MCP", self.kit.url + "/mcp"), mock.patch.object(linear_shapes, "PAUSE", 0), mock.patch.dict(os.environ)):
            p.start(); self.addCleanup(p.stop)
        for s in linear_once.SIGNALS:
            self.addCleanup(signal.signal, s, signal.getsignal(s))

    def answer(self, name, args):
        """What Linear might say: an object as text or as structuredContent, prose, a tool that failed, or a refusal."""
        self.asked.append((name, args))
        if name in self.over:
            return self.over[name]
        failed = lambda text: {"isError": True, "content": [{"type": "text", "text": text}]}
        given = lambda v: {"content": [{"type": "text", "text": json.dumps(v)}], **({} if self.text else {"structuredContent": v})}
        def some(entity, select):
            for f in select or ():
                if f not in entity:
                    raise KeyError(f)
            return {k: v for k, v in entity.items() if not select or k in (*select, "id", "entityName")}
        select = args.get("select")
        try:
            if name == "DescribeEntityTypes":
                return {"content": [{"type": "text", "text": DESCRIBED}]}
            if name == "ReadSkillGuide":
                return {"content": [{"type": "text", "text": GUIDE}]}
            if name == "GetCurrentUser":
                return given({**ANN, **({"organization": {"id": ID(9), "name": "Zimmerle Works", "urlKey": "zimco"}} if select else {})})
            if name == "RetrieveEntities":
                out = []
                for e in args["entities"]:
                    kinds = {"Team": [TEAM], "Project": [PROJECT], "Document": [DOC], "Issue": [issue(n) for n in range(1, 12)]}[e["type"]]
                    found = [k for k in kinds if e["id"] in (k["id"], k.get("identifier"), k.get("url"), k.get("slugId"))]
                    if not found:
                        return failed(f"No Issue {e['id']} in the workspace of Ann Zimmerle.")
                    out.append(some(found[0], args.get("selectByType", {}).get(e["type"])))
                return given({"entities": out})
            if name == "ListIssues":
                if "parentIssue" in args.get("filter", {}):
                    return f"Kestrel blade 2 cracks is no filter for {ANN['email']}"
                skip = args.get("skip", 0)
                return given({"page": {"offset": skip, "hasMore": True, "nextOffset": 5}, "items": [some(issue(n), select) for n in range(1 + skip, 1 + skip + args["limit"])][:11 - skip]})
            if name == "QueryIssueActivity":
                return {"content": [{"type": "text", "text": "Ann Zimmerle moved KZQ-2 to Simmering\nMirela: no"}]}
            return given({"items": {"ListTeams": [TEAM], "ListUsers": [ANN], "ListProjects": [PROJECT], "ListIssueLabels": [LABEL], "ListDocuments": [DOC], "SearchEntities": [DOC]}[name]})
        except KeyError as e:
            return f"Unknown field or tool {e} asked by annz of KZQ" if select or name == "RetrieveEntities" else f"Tool {name} not found"

    def run_it(self, *flags):
        """(exit code, what was printed, what the file says); whatever happened, nothing of the workspace is in them, and the sign-in is over."""
        shown, code = io.StringIO(), 0
        with redirect_stdout(shown), redirect_stderr(shown):
            try:
                linear_shapes.main([*flags, str(self.file)])
            except SystemExit as e:
                code = 1
                print(e)
        text = self.file.read_text() if self.file.exists() else ""
        everything = (text + shown.getvalue()).lower()
        self.assertEqual(sorted(s for s in SECRETS if s in everything or json.dumps(s)[1:-1] in everything), [])
        self.assertNotIn("traceback", everything)
        self.assertEqual((self.kit.live, self.kit.count("revoke")), (set(), 2))
        self.assertEqual({m for m, _, _ in self.kit.calls} - {"tools/call"}, set())
        self.assertLessEqual({n for n, _ in self.asked}, {*linear_shapes.READ_ONLY, "NoSuchTool"})
        self.assertLessEqual(len(self.asked), linear_shapes.CALLS)
        return code, shown.getvalue(), text and json.loads(text)

    def of(self, out, what):
        [call] = [c for c in out["calls"] if c["what"] == what]
        return call

    def test_only_the_shapes_are_kept(self):
        for self.text in (False, True):
            with self.subTest(text=self.text):
                self.kit.seen.clear()
                code, shown, out = self.run_it()
                self.assertEqual((code, out["complete"], out["not_asked"]), (0, True, 0))
                self.assertNotIn("interface", self.file.read_text())
                labels = self.of(out, "one issue: labels")
                self.assertEqual(labels["arguments"], {"entities": [{"type": "Issue", "id": "<uuid>"}], "selectByType": {"Issue": {"labels": True}}})
                self.assertEqual((labels["answered"], labels["shape"]["entities"]["<list>"]), ("text" if self.text else "structuredContent", 1))
                self.assertEqual(labels["shape"]["entities"]["items"][0]["labels"]["items"], [{"id": "<uuid>", "name": "<text 9>", "color": "<text 7>", "isGroup": False, "parent": {"id": "<uuid>", "name": "<text 14>"}}])
                self.assertEqual(self.of(out, "one issue: relations")["shape"]["entities"]["items"][0]["relations"],
                                 {"<list>": 3, "items": [{"type": "Blocked by", "issue": {"identifier": "<identifier>", "title": "<text 13>"}}, {"type": "<text 12>", "issue": None}]})
                [comment] = self.of(out, "one issue: comments")["shape"]["entities"]["items"][0]["comments"]["items"]
                self.assertEqual(comment["reactions"], {"<key 1>": "<text 2>", "<key 2>": 0, "<keys>": 3})
                issue = self.of(out, "issues of a project, with nothing selected")["shape"]["items"]["items"][0]
                self.assertEqual([issue[k] for k in ("statusType", "status", "updatedAt", "createdAt", "url", "priority")],
                                 ["started", "<text 9>", "9999-99-99T99:99:99.999Z", "9999-99-99", "linear.app/*/issue/<identifier>/*", {"value": 0, "label": "High"}])
                refused = self.of(out, "one issue: sortOrder")
                self.assertEqual((refused["failed"], refused["refusal"]), ({"reason": "refused", "code": -32602}, ["Unknown field or tool 'sortOrder' asked by <word> of <word>"]))
                self.assertEqual(out["descriptions"], {"list_and_alone_are_the_same": True, "alone_twice_is_the_same": True, "ends_in_a_newline": True, "tags": ["linear-image", "user"]})
                activity = self.of(out, "comments of an issue")
                self.assertEqual((activity["content"], activity["failed"]["reason"]), ([{"type": "text", "length": 48, "lines": 2, "json": False}], "no object"))
                self.assertEqual(activity["outline"], [["<text 19><identifier><text 13>", "<key>: <text 2>"]])
                self.assertEqual(self.of(out, "an issue that does not exist")["refusal"], ["No Issue ZZZ-999999 in the workspace of <word>."])
                self.assertEqual(activity["limits"], {"x-ratelimit-requests-remaining": "7"})
                self.assertIn(f"Made {len(self.asked)} calls", shown)
                self.asked.clear()

    def test_linears_own_words_are_kept_without_what_is_real_in_them(self):
        code, shown, out = self.run_it("--keep-linears-own-words")
        [types] = self.of(out, "types")["own_words"]
        self.assertTrue(types.startswith(DESCRIBED[:DESCRIBED.index("For example")]))
        self.assertIn("For example, <removed> sets <removed> to <removed>; <removed> agrees. Write to <removed>.", types.replace("<removed> <removed>", "<removed>"))
        self.assertIn("Use $is and $any.", self.of(out, "the guide to filters")["own_words"][0])
        self.assertEqual(self.of(out, "a tool that does not exist")["refusal"], ["Tool NoSuchTool not found"])
        self.assertIn("It also keeps Linear's own descriptions of its fields and its guide to filters.", shown)
        self.assertIn("were replaced by <removed>", shown)
        self.assertIn({"types": ["IssueRelation", "Attachment"]}, [a for _, a in self.asked])

    def test_a_signal_and_a_failing_step_still_write_and_revoke(self):
        with mock.patch.object(linear_shapes.Shapes, "where", side_effect=TypeError("Ann Zimmerle")):
            code, _, out = self.run_it("--keep-linears-own-words")
        self.assertEqual((code, out["complete"]), (1, False))
        self.assertIn("documents of all", [c["what"] for c in out["calls"]])
        self.kit.seen.clear(); self.asked.clear()
        with mock.patch.object(linear_shapes.Shapes, "lists_of_tickets", side_effect=lambda: signal.raise_signal(signal.SIGTERM)):
            code, shown, out = self.run_it("--keep-linears-own-words")
        self.assertEqual((code, out["failed"]["reason"]), (1, "stopped"))
        self.assertIn("ended early: stopped", shown)
        self.assertEqual([c["own_words"] for c in out["calls"] if "own_words" in c], [["<removed>"]] * 3)
        self.assertEqual({t for c in out["calls"] for t in c.get("refusal", ())}, {"<removed>"})  # what is real in them was not all known yet

    def test_a_real_name_among_the_types_is_no_word_of_linears(self):
        """Names stand in the type text at a property's place, and as keys in an answer."""
        self.over["DescribeEntityTypes"] = {"content": [{"type": "text", "text": DESCRIBED + "\ninterface Borealis {\n  annz?: string;\n  mirela: string;\n  archivedBy?: User;\n  relations: List<Kestrel>;\n}\nKestrel: a type"}]}
        self.over["ListUsers"] = {"structuredContent": {"users": [ANN, {**ANN, "id": ID(8), "displayName": "Mirela"}], "annz": 1, "archivedBy": None}}
        for flags in ((), ("--keep-linears-own-words",)):
            with self.subTest(flags):
                self.kit.seen.clear(); self.asked.clear()
                _, _, out = self.run_it(*flags)
                self.assertEqual({k for k in self.of(out, "people")["shape"]}, {"users", "<removed>", "archivedBy"})
                self.assertEqual(self.of(out, "the types of relations and attachments")["arguments"], {"types": ["IssueRelation", "Attachment", "<text 7>"]})

    def test_a_refusal_that_quotes_names(self):
        """Names that are words of the tool definitions too, and a short one in another case."""
        team = {**TEAM, "key": "OPS", "name": "Release Notes"}
        self.over["ListTeams"] = {"structuredContent": {"items": [team]}}
        self.over["SearchEntities"] = "Entity not found: Issue. In team release notes (ops, Ops) of the workspace Zimmerle Works, ask ANNZ about customer 12."
        said = self.of(self.run_it()[2], "a search: Issue")["refusal"][0]
        self.assertTrue(said.startswith("Entity not found: Issue. In team <word> ("), said)
        self.assertNotRegex(said.lower(), r"release|notes|\bops|\bworks\b|annz|12")

    def test_an_empty_workspace(self):
        nothing = {"structuredContent": {"items": []}}
        self.over = {t: nothing for t in ("ListTeams", "ListProjects", "ListIssues", "ListDocuments", "ListIssueLabels", "SearchEntities")}
        code, shown, out = self.run_it()
        self.assertEqual((code, out["complete"], out["not_asked"]), (1, False, 0))
        self.assertLessEqual({"a project", "a ticket", "a document", "a team", "a label group"}, set(out["lacking"]))
        self.assertIn("or did not show them: a project, a ticket", shown)
        self.assertEqual(self.of(out, "a tool that does not exist")["refusal"], ["Tool NoSuchTool not found"])  # the names there are, were told

    def test_a_run_that_did_not_learn_the_names_is_not_whole(self):
        """Then Linear's own words are taken out, and he must know that something is missing."""
        self.over["ListUsers"] = "not for you"
        code, shown, out = self.run_it("--keep-linears-own-words")
        self.assertEqual((code, out["complete"], self.of(out, "types")["own_words"]), (1, False, ["<removed>"]))
        self.assertIn("an answer about people", shown)

    def test_answers_that_are_only_text(self):
        prose = lambda text: {"content": [{"type": "text", "text": text}]}
        one = f"# KZQ-2: Kestrel blade 2 cracks\n  id: {ID(102)}\n  status: Simmering\n  statusType: started\n  Mirela: said no\n"
        self.over = {"ListIssues": prose(f"Found 2 for Ann Zimmerle\n{one}\n- identifier: KZQ-3\n  title: Fire Borealis"), "ListProjects": prose(f'<project id="{ID(4)}" name="Project Nightjar">\n</project>')}
        _, _, out = self.run_it("--keep-linears-own-words")
        self.assertEqual(self.of(out, "issues by last change, a day")["outline"][0],
                         ["<text 24>", "# <identifier><text 24>", "  id: <uuid>", "  status: <text 9>", "  statusType: started", "  <key>: <text 7>", "", "- identifier: <identifier>", "  title: <text 13>"])
        self.assertEqual(self.of(out, "projects")["outline"], [["<project id=<uuid> name=<text 16>>", "</project>"]])
        self.assertIn(("QueryIssueActivity", {"issues": [{"id": ID(102)}], "limit": 10}), self.asked)  # what the next calls need came from the text

    def test_no_more_calls_than_the_limit(self):
        with mock.patch.object(linear_shapes, "CALLS", 9):
            code, _, out = self.run_it()
        self.assertEqual((code, len(self.asked), out["not_asked"] > 0), (1, 9, True))

    def test_only_tools_that_read_are_called(self):
        tools = {t["name"]: t["annotations"]["readOnlyHint"] for t in json.loads(linear_shapes.FIXTURE.read_text())["tools"]}
        self.assertEqual({tools[t] for t in linear_shapes.READ_ONLY}, {True})
        server = linear_once.reader("Bearer x", set(), linear_shapes.Shapes().allowed, 9)
        for name, arguments in (("CreateIssue", {}), ("NoSuchTool", {"a": 1}), ("DeleteIssue", {})):
            with self.assertRaisesRegex(ValueError, "no such thing"):
                server.call(name, arguments)
        with self.assertRaises(ValueError):
            server.start()
        self.assertEqual(self.kit.calls, [])


if __name__ == "__main__":
    unittest.main()
