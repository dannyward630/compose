import hermetic  # first: no test sees the real home
import contextlib, io, json, os, sys, tempfile, time, unittest, urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
os.environ["HERDR_ENV"] = ""

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
for _m in [m for m in sys.modules if m.startswith("fc_") and m not in ("fc_cost", "fc_mcp", "fc_sessions")]: del sys.modules[_m]
import fc_artifacts, fc_config, fc_core, fc_fleetview, fc_linearapi, fc_signlinear  # noqa: E402

HEX, DOC = "0123456789abcdef" * 2, "1AbCdEfGhIjKlMnOpQrStUvWxYz"
FIGMA, LINEAR, HUB = "https://www.figma.com/design/AbC123", "https://linear.app/acme", "https://github.com/acme/shop"


def shown(text):
    return [(kind, title, url) for kind, _, title, url in fc_artifacts.links(text)]


class Links(unittest.TestCase):
    def test_each_kind_is_taken_without_its_query_and_fragment(self):
        for text, want in (
                (f"{FIGMA}/Autofill-panel?node-id=1-2&t=secret", ("figma", "Autofill panel", FIGMA + "?node-id=1-2")),
                (f"{FIGMA}?t=secret&node-id=1%3A2#x", ("figma", "Figma file", FIGMA + "?node-id=1-2")),
                (f"{FIGMA}?node-id=secret", ("figma", "Figma file", FIGMA)),
                (f"{FIGMA}/branch/Xy9/Name", ("figma", "Name", FIGMA + "/branch/Xy9")),
                ("https://figma.com/board/AbC123/Flow", ("figma", "Flow", "https://www.figma.com/board/AbC123")),
                (f"{LINEAR}/issue/job-12/pause-a-fill#comment-1", ("linear", "Pause a fill", LINEAR + "/issue/JOB-12")),
                (f"{LINEAR}/issue/JOB-12", ("linear", "JOB-12", LINEAR + "/issue/JOB-12")),
                (f"{LINEAR}/project/job-import-0123456789ab/overview?x=1", ("linear", "Job import", LINEAR + "/project/job-import-0123456789ab")),
                (f"{LINEAR}/document/0123456789ab", ("linear", "Linear document", LINEAR + "/document/0123456789ab")),
                (f"{HUB}/pull/41/files?token=secret#diff", ("github", "shop#41", HUB + "/pull/41")),
                (f"{HUB}/issues/7", ("github", "shop#7", HUB + "/issues/7")),
                (f"https://www.notion.so/acme/Launch-plan-{HEX}?pvs=4", ("doc", "Launch plan", f"https://www.notion.so/acme/Launch-plan-{HEX}")),
                (f"https://docs.google.com/spreadsheets/u/0/d/{DOC}/edit?usp=secret#gid=0", ("doc", "Google Sheet", f"https://docs.google.com/spreadsheets/d/{DOC}"))):
            with self.subTest(text):
                self.assertEqual(shown(text), [want])

    def test_a_look_alike_or_another_page_is_not_taken(self):
        for url in ("http://www.figma.com/design/AbC123", "https://figma.com.example.org/design/AbC123", "https://figma.com@example.org/design/AbC123",
                    "https://me@www.figma.com/design/AbC123", "https://www.figma.com:8443/design/AbC123", "https://example.org/?u=https://www.figma.com/design/AbC123",
                    "https://www.figma.com/community/AbC123", "https://github.com/acme/shop/pull/41x", "https://github.com/acme/shop/pulls", "https://www.figma.com/design/AbC...", "https://gist.github.com/acme/shop/pull/41",
                    f"{LINEAR}/settings/api", f"{LINEAR}/issue/none", "https://www.notion.so/Launch-plan", "https://docs.google.com/document/d/e", "https://[figma.com/design/AbC123"):
            with self.subTest(url):
                self.assertEqual(shown(url), [])

    def test_the_words_of_a_link_are_its_title_unless_they_are_an_address(self):
        for text, title in ((f"see [**The  panel**]({FIGMA}/Name).", "The panel"), (f"[{FIGMA}?t=secret]({FIGMA}?t=secret)", "Figma file"), (f"[figma.com/x?t=secret]({FIGMA}/Name)", "Name"),
                            (f"({FIGMA}/Name)", "Name"), (f"**{FIGMA}/Name**, and", "Name"), (f"<{FIGMA}/Name>", "Name"), (f"[]({FIGMA})", "Figma file")):
            with self.subTest(text):
                self.assertEqual(shown(text), [("figma", title, FIGMA)])

    def test_the_same_thing_is_one_entry_with_the_better_title(self):
        self.assertEqual(shown(f"{HUB}/pull/41 {HUB}/pull/42. [Read the job]({HUB}/issues/41) {FIGMA} {FIGMA}?node-id=1-2"),
                         [("github", "Read the job", HUB + "/pull/41"), ("github", "shop#42", HUB + "/pull/42"), ("figma", "Figma file", FIGMA), ("figma", "Figma file", FIGMA + "?node-id=1-2")])


class Projects(unittest.TestCase):
    def setUp(self):
        self.wt = Path(tempfile.mkdtemp())
        self.projects = {}
        for p in (mock.patch.object(fc_core, "checkout", return_value=SimpleNamespace(common="c")), mock.patch.object(fc_core, "all_projects", side_effect=lambda *_, **__: self.projects),
                  mock.patch.object(fc_core, "read_link", return_value={"project": LINEAR + "/project/import-abc"}), mock.patch.object(fc_fleetview.fc_repos, "repo_name", return_value="acme/shop"),
                  mock.patch.object(fc_fleetview.fc_repos, "read_all", return_value={fc_config.WORKSPACE: {"Acme/Shop": "/code/shop"}})):
            p.start()
            self.addCleanup(p.stop)

    def project(self, slug, said, figma="AbC123"):
        proj = self.wt / ".compose" / slug
        (proj / "results").mkdir(parents=True)
        (proj / "linear.json").write_text(json.dumps({"feature": "JOB-1", "figma": figma}))
        (proj / "results" / "prs.json").write_text('{"b": 41}')
        (proj / "pr_text.json").write_text('{"b": {"title": "Read the job"}}')
        (proj / "results" / "tasks.json").write_text(json.dumps({
            "feature": {"id": "JOB-1", "title": "Import", "description": f"{LINEAR}/issue/JOB-5 {LINEAR}/issue/JOB-12"},
            "issues": {"JOB-5": {"title": "A story", "labels": ["Story"], "description": said}, "JOB-12": {"title": "Parse the page", "parentId": "JOB-5"}},
            "tasks": [{"id": "001", "linear": "JOB-12", "title": "Parse the page", "figma_nodes": ["3:4"]}]}))
        self.projects[slug] = (self.wt, proj)

    def run_cmd(self, managers=(), live=False, work=None):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            fc_artifacts.cmd_artifacts(SimpleNamespace(repos=["."], manager=managers, live=live, work=work))
        return json.loads(out.getvalue())

    def test_the_file_on_record_then_the_tickets_links_without_what_the_app_shows(self):
        self.project("shop", f"{HUB}/pull/41 {LINEAR}/issue/JOB-1 {FIGMA}/Panel {HUB}/pull/9")
        self.project("odd", ["not text"], figma=None)
        self.project("bare", "", figma=None)  # its task names a node and no file
        bare, odd, shop = self.run_cmd()["projects"]
        self.assertEqual([x["kind"] for x in bare["links"]], ["linear"])
        self.assertEqual((odd["project"], odd["links"]), ("odd", []))
        self.assertEqual((shop["project"], shop["worktree"]), ("shop", str(self.wt)))
        self.assertEqual([(x["kind"], x["title"], x["url"], x["main"], x["at"]) for x in shop["links"]],
                         [("figma", "Panel", FIGMA, True, None), ("linear", "Parse the page", LINEAR + "/issue/JOB-12", False, None),
                          ("github", "shop#9", HUB + "/pull/9", False, None), ("figma", "Parse the page", FIGMA + "?node-id=3-4", False, None)])

    def test_a_link_of_the_chat_has_the_title_on_record(self):
        self.project("shop", "")
        log = Path.home() / ".claude" / "projects" / "a" / "ab-1.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(claude(f"[here]({LINEAR}/issue/JOB-12) and {HUB}/pull/41"))
        got = self.run_cmd([("s/w1:p1", "claude", "ab-1"), ("k", "grok", "ab-1"), ("gone", "claude", "../zz")])["managers"]
        self.assertEqual([(m["key"], [x["title"] for x in m["links"]]) for m in got], [("s/w1:p1", ["Parse the page", "Read the job"]), ("k", []), ("gone", [])])
        self.assertEqual(set(got[0]["links"][0]), {"kind", "title", "url", "main", "at"})

    def live(self, answer, key="k", pulls=None, managers=(), work=None):
        """What `--live` prints with `answer`: Linear's issues as {id: (title, state name, type, parent, labels)}, or the error it gives; `pulls` is what GitHub says."""
        def gql(query, variables):
            f = variables["filter"]
            self.asked.append(f)
            if isinstance(answer, BaseException):
                raise answer
            ids, parents = ({i for part in f.get("or", [f]) for i in (part.get("parent", {}) if of else part).get("id", {}).get("in", [])} for of in (False, True))
            nodes = [{"identifier": i, "title": t, "url": f"{LINEAR}/issue/{i}/x", "state": {"name": s, "type": y}, "parent": up and {"identifier": up}, "labels": {"nodes": [{"name": n} for n in labels]}}
                     for i, (t, s, y, up, *labels) in answer.items() if i in ids or up in parents]
            at = int(variables["after"] or 0)  # two in a page
            return {"issues": {"nodes": nodes[at:at + 2], "pageInfo": {"hasNextPage": at + 2 < len(nodes), "endCursor": str(at + 2)}}}
        self.asked = []
        with mock.patch.object(fc_linearapi, "linear_gql", gql), mock.patch.object(fc_config, "LINEAR_KEY", key), \
                mock.patch.object(fc_fleetview, "gh_answer", return_value=(pulls or {}, "")) as self.gh:
            return self.run_cmd(managers, live=True, work=work)

    NOW = {"JOB-1": ("New name", "In Progress", "started", None), "JOB-5": ("Story", "Done", "completed", "JOB-1", "Story"), "JOB-12": ("Parse", "Duplicate", "duplicate", "JOB-5"), "JOB-7": ("Seven", "Todo", "unstarted", None)}

    def test_live_reads_every_ticket_at_once_and_puts_what_is_done_last(self):
        self.project("shop", f"{LINEAR}/issue/JOB-7 {LINEAR}/issue/JOB-8 {HUB}/pull/9 {HUB}/issues/8 https://github.com/other/x/pull/3 https://linear.app/other/issue/JOB-1")
        self.project("twin", "")
        before = {p: p.read_text() for _, proj in self.projects.values() for p in proj.rglob("*.json")}
        got = self.live(self.NOW, pulls={9: {"state": "merged", "review": ""}})
        self.assertEqual(self.asked, [{"or": [{"id": {"in": ["JOB-1", "JOB-12", "JOB-5", "JOB-7", "JOB-8"]}}, {"parent": {"id": {"in": ["JOB-1"]}}}]}] * 2)  # and its second page
        self.gh.assert_called_once_with("acme/shop", [9])
        self.assertEqual((got["linear"], got["projects"][0]["linear"], abs(got["read_at"] - time.time()) < 5), ("", "", True))
        shop = got["projects"][0]
        self.assertEqual(shop["tickets"], [{"id": "JOB-1", "title": "New name", "status": "In Progress", "url": LINEAR + "/issue/JOB-1", "feature": True},
                                           {"id": "JOB-5", "title": "Story", "status": "Done", "url": LINEAR + "/issue/JOB-5", "feature": False}])
        self.assertEqual([(x["title"], x.get("status", "-"), x.get("done")) for x in shop["links"]],
                         [("Figma file", "-", None), ("Seven", "Todo", None), ("JOB-8", None, None), ("shop#8", "-", None), ("x#3", "-", None), ("JOB-1", "-", None), ("Parse the page", "-", None),
                          ("Parse", "Canceled", True), ("shop#9", "-", True)])
        self.assertEqual({p: p.read_text() for p in before}, before)

    def test_the_stories_are_the_features_children_of_now(self):
        self.project("shop", "")
        added = {**self.NOW, "JOB-10": ("Added", "Todo", "unstarted", "JOB-1", "Story"), "JOB-9": ("A loose task", "Todo", "unstarted", "JOB-1"), "JOB-5": ("Moved", "Todo", "unstarted", "JOB-2", "Story")}
        stories = lambda now: [t["id"] for t in self.live(now)["projects"][0]["tickets"]]
        self.assertEqual(stories(added), ["JOB-1", "JOB-10"])
        self.assertEqual(stories({**added, "JOB-5": ("Its label is gone, its task is not", "Todo", "unstarted", "JOB-1")}), ["JOB-1", "JOB-5", "JOB-10"])
        link = self.projects["shop"][1] / "linear.json"
        link.write_text(json.dumps({"feature": "JOB-1", "stories": ["JOB-5"]}))  # the others are other projects'
        self.assertEqual(stories({**added, **{"JOB-5": self.NOW["JOB-5"]}}), ["JOB-1", "JOB-5"])

    def test_nothing_is_asked_about_a_project_of_another_workspace(self):
        self.project("shop", f"{LINEAR}/issue/JOB-7")
        log = Path.home() / ".claude" / "projects" / "a" / "ab-1.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(claude(f"{LINEAR}/issue/JOB-7"))
        chat = [("k", "claude", "ab-1")]
        for held in ({"work": {"Acme/Shop": "/code/shop"}}, {}, {"own": {}}, {"own": {"own/bare": "/code/bare"}}, {"own": {"own/till": "/code/till"}}):  # also one recorded nowhere
            for name in ("acme/shop", None):  # and one without a remote
                with self.subTest(held=held, name=name), mock.patch.object(fc_fleetview.fc_repos, "read_all", return_value=held), mock.patch.object(fc_config, "WORKSPACE", "own"), \
                        mock.patch.object(fc_fleetview.fc_repos, "repo_name", return_value=name), \
                        mock.patch.object(fc_core, "read_link", side_effect=lambda at: {"/code/bare": {}, "/code/till": {"project": "https://linear.app/own/project/x"}}.get(at, {"project": LINEAR + "/project/x"})):
                    with mock.patch.object(fc_config, "LINEAR_KEY", "k"), mock.patch.object(fc_signlinear, "post") as post, mock.patch.object(fc_linearapi, "door") as door, \
                            mock.patch.object(fc_fleetview, "gh_answer", return_value=({}, "")):
                        got = self.run_cmd(chat, live=True)
                    self.assertEqual((post.call_count, door.call_count), (0, 0))
                    [shop] = got["projects"]
                    self.assertEqual((got["linear"], shop["linear"], "tickets" in shop), ("other_workspace", "other_workspace", False))
                    self.assertFalse([x for x in shop["links"] + got["managers"][0]["links"] if "status" in x])

    def test_beside_another_workspaces_project_only_ours_is_asked_about(self):
        self.project("shop", f"{LINEAR}/issue/JOB-7 https://linear.app/own/issue/OWN-7")
        theirs, self.wt = self.wt, Path(tempfile.mkdtemp())
        self.project("till", "")
        with mock.patch.object(fc_fleetview.fc_repos, "read_all", return_value={"own": {"own/till": "/code/till"}, "work": {"acme/shop": "/code/shop"}}), mock.patch.object(fc_config, "WORKSPACE", "own"), \
                mock.patch.object(fc_core, "read_link", side_effect=lambda at: {"project": f"https://linear.app/{'acme' if at in (theirs, str(theirs), '/code/shop') else 'own'}/project/x"}):
            got = self.live(self.NOW)
            self.assertEqual((got["linear"], [p["linear"] for p in got["projects"]]), ("no_answer", ["other_workspace", "no_answer"]))  # a failure is named first
            self.assertNotIn("JOB-7", str(self.asked))
            self.assertIn("OWN-7", str(self.asked))
            del self.projects["till"]  # only a link of its is ours, and that has no answer
            self.assertEqual(self.live(RuntimeError())["linear"], "no_answer")

    def test_what_could_not_be_read_is_said(self):
        self.project("shop", "")
        self.project("odd", "")
        (self.projects["odd"][1] / "results" / "prs.json").write_text("[1]")
        got = self.run_cmd()
        self.assertEqual(([p["project"] for p in got["projects"]], [(x["asked"], x["project"]) for x in got["left_out"]]), (["shop"], [(".", "odd")]))
        with mock.patch.object(fc_artifacts, "_drawn", side_effect=ValueError):
            got = self.live(self.NOW)
        self.assertEqual((got["linear"], got["projects"][0]["linear"], "tickets" in got["projects"][0]), ("no_answer", "no_answer", False))

    def test_only_the_work_that_is_named_is_read_and_asked_about(self):
        self.project("shop", f"{HUB}/pull/9")
        shop, self.wt = self.wt, Path(tempfile.mkdtemp())
        self.project("till", f"{LINEAR}/issue/JOB-7 {HUB}/pull/8")
        with mock.patch.object(fc_fleetview, "project_view", wraps=fc_fleetview.project_view) as read:
            got = self.live(self.NOW, work=[f"{shop}/", "/gone"])
        self.assertEqual(([p["project"] for p in got["projects"]], got["left_out"], read.call_count), (["shop"], [], 1))
        self.assertNotIn("JOB-7", str(self.asked))
        self.gh.assert_called_once_with("acme/shop", [9])
        self.assertEqual([p["project"] for p in self.run_cmd()["projects"]], ["shop", "till"])

    def test_a_silent_linear_is_named_and_gives_no_tickets(self):
        self.project("shop", f"{LINEAR}/issue/JOB-7")
        refused = urllib.error.HTTPError("u", 401, "no", {}, None)
        for answer, key, why in ((None, None, "missing_key"), (fc_signlinear.SignInNeeded("x"), "k", "signed_out"), (fc_signlinear.TurnedAway("x"), "k", "signed_out"), (refused, "k", "signed_out"),
                                 (RuntimeError("secret"), "k", "no_answer"), (SystemExit("secret"), "k", "no_answer")):
            with self.subTest(why, answer=answer), contextlib.redirect_stderr(io.StringIO()) as err:
                got = self.live(answer, key)
                shop = got["projects"][0]
                self.assertEqual((got["linear"], shop["linear"], "tickets" in shop, any("status" in x for x in shop["links"]), err.getvalue()), (why, why, False, False, ""))
        with mock.patch.object(fc_signlinear, "ended", return_value="x"):
            self.assertEqual(self.live(None, None)["linear"], "signed_out")
        with mock.patch.object(fc_artifacts, "SECONDS", 0.01), mock.patch.object(fc_artifacts, "_rows", side_effect=lambda *_: time.sleep(0.2)):
            self.assertEqual(self.live({})["linear"], "no_answer")
        other = self.live({"JOB-7": self.NOW["JOB-7"]})  # Linear answered and has not the feature: it is another workspace's
        self.assertEqual((other["linear"], other["projects"][0]["linear"], "tickets" in other["projects"][0]), ("no_answer", "no_answer", False))
        self.assertNotIn("linear", self.run_cmd())

    def test_a_browser_sign_in_is_asked_in_parts_its_tool_takes(self):
        self.project("shop", " ".join(f"{LINEAR}/issue/JOB-{n}" for n in range(20, 32)))
        with mock.patch.dict(fc_signlinear.TOKENS, {"k": "own"}):
            self.live(self.NOW)
        parts = self.asked
        self.assertEqual(sorted(len(f["id"]["in"]) for f in parts if "id" in f), [5, 10])
        self.assertIn({"parent": {"id": {"in": ["JOB-1"]}}}, parts)


def stamp(days=0):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - days * 86400))


def claude(text, days=0, kind="assistant", **row):
    return json.dumps({"type": kind, "timestamp": stamp(days), "message": {"content": [{"type": "text", "text": text}]}, **row}) + "\n"


def pr(n):
    return f"{HUB}/pull/{n}"


class Conversations(unittest.TestCase):
    def setUp(self):
        self.log = Path(tempfile.mkdtemp()) / "ab-1.jsonl"

    def read(self, agent="claude"):
        return [int(x["url"].rsplit("/", 1)[1]) for _, x in fc_artifacts.conversation(agent, str(self.log))]

    def add(self, text):
        with open(self.log, "a") as f:
            f.write(text)

    def test_only_what_the_person_and_the_manager_wrote(self):
        tool = {"type": "tool_result", "content": pr(9)}
        queued = lambda kind: json.dumps({"type": "attachment", "timestamp": stamp(), "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": pr(3), "origin": {"kind": kind}}}) + "\n"
        self.log.write_text(claude(pr(1)) + claude(f"{pr(2)} <system-reminder>{pr(9)}</system-reminder>", kind="user") + queued("human") + queued("agent").replace("pull/3", "pull/9")
                            + claude(pr(9), isSidechain=True) + claude(pr(9), kind="user", isMeta=True) + claude("compose: " + pr(9), kind="user") + claude(pr(9), kind="user", origin={"kind": "agent"})
                            + claude("", kind="user", message={"content": [tool]}) + claude("", message={"content": [{"type": "tool_use", "input": {"command": pr(9)}}]}))
        self.assertEqual(self.read(), [1, 2, 3])
        row = lambda role, text: json.dumps({"type": "message", "timestamp": stamp(), "message": {"role": role, "content": [{"type": "text", "text": text}, {"type": "toolCall", "arguments": pr(9)}]}}) + "\n"
        self.log.write_text(row("user", f'<skill name="x">{pr(9)}\n</skill>\n\n{pr(1)}') + row("assistant", pr(2)) + row("toolResult", pr(9)) + row("system", pr(9)))
        self.assertEqual(self.read("pi"), [1, 2])
        item = lambda kind, block: json.dumps({"type": "event_msg", "timestamp": stamp(), "payload": {"type": "item_completed", "item": {"type": kind, "content": [block]}}}) + "\n"
        self.log.write_text(item("UserMessage", {"type": "text", "text": pr(1)}) + item("AgentMessage", {"type": "Text", "text": pr(2)}) + item("Reasoning", {"type": "Text", "text": pr(9)}))
        self.assertEqual(self.read("codex"), [1, 2])

    def test_reading_goes_on_after_the_last_whole_line(self):
        half = claude(pr(3))
        self.log.write_text(claude(pr(1), 2) + claude(pr(2), 1) + half[:-9])
        self.assertEqual(self.read(), [2, 1])
        self.add(half[-9:])
        with mock.patch.object(fc_artifacts, "links", wraps=fc_artifacts.links) as links:
            self.assertEqual((self.read(), links.call_count), ([3, 2, 1], 1))
            self.assertEqual((self.read(), links.call_count), ([3, 2, 1], 1))

    def test_the_first_read_begins_at_a_whole_line_near_the_end(self):
        last = claude(pr(2)) + claude(pr(3))
        self.log.write_text(claude(pr(1)) + last)
        for size, want in ((len(last), [2, 3]), (len(last) - 1, [3])):
            with self.subTest(size), mock.patch.object(fc_artifacts, "FIRST", size):
                self.assertEqual(self.read(), want)
            for kept in fc_artifacts.folder().glob("*.json"):
                kept.unlink()

    def test_a_file_cut_short_or_replaced_is_read_anew(self):
        self.log.write_text(claude(pr(1)) + claude(pr(2)))
        self.read()
        self.log.write_text(claude(pr(3)))
        self.assertEqual(self.read(), [3])
        other = self.log.with_name("new")
        other.write_text(claude(pr(4)) + claude(pr(5)))
        os.replace(other, self.log)
        self.assertEqual(self.read(), [4, 5])

    def test_what_is_kept_is_private_and_goes_when_unused(self):
        self.log.write_text(claude(pr(1), 15) + claude(pr(2), 13))
        old = fc_artifacts.folder() / "old.json"
        old.parent.mkdir(parents=True)
        old.write_text("{}")
        os.utime(old, (0, 0))
        self.assertEqual(self.read(), [2])
        fc_artifacts._prune()
        kept, = fc_artifacts.folder().iterdir()
        self.assertEqual((kept.stat().st_mode & 0o777, fc_artifacts.folder().stat().st_mode & 0o777), (0o600, 0o700))
        kept.write_text("[]")  # damaged: read anew
        self.assertEqual(self.read(), [2])

    def test_a_conversation_is_found_by_its_id(self):
        for agent, path in (("claude", ".claude/projects/a/ab-1.jsonl"), ("pi", ".pi/agent/sessions/a/2026_ab-1.jsonl"), ("codex", ".codex/sessions/2026/12/30/rollout-2026-ab-1.jsonl")):
            at = Path.home() / path
            at.parent.mkdir(parents=True)
            at.touch()
            for session in ("ab-1", "/gone/2026_ab-1.jsonl"):
                self.assertEqual(fc_artifacts.log_of(agent, session), at)
