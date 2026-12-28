"""python3 scripts/linear_shapes.py [--keep-linears-own-words] <file>: sign in to Linear in the browser once, call tools that only read, and
write the shapes of their answers to <file> as JSON; then end the sign-in again (linear_once). No name, text or id of the workspace is kept:
a value is written as its kind unless it is a public word of Linear's (`shape`), and what is left is looked through at the end (`look`).
With the flag, what Linear's own documentation and its refusals say is kept too, without the real values seen elsewhere."""
import json, re, sys, time
from pathlib import Path
import linear_once

FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "linear_agent" / "tools-2026-12-28.json"
READ_ONLY = ("GetCurrentUser", "DescribeEntityTypes", "ReadSkillGuide", "ListTeams", "ListUsers", "ListProjects", "ListIssues", "ListIssueLabels",
             "ListDocuments", "RetrieveEntities", "QueryIssueActivity", "SearchEntities")
NO_TOOL = "NoSuchTool"  # called once, to see the refusal
CALLS, PAUSE = 80, 0.25
TYPES = ("Issue", "Project", "Document", "Comment", "IssueLabel", "Team", "WorkflowState", "User", "ProjectMilestone")
ISSUE = ("id", "identifier", "title", "description", "status", "statusType", "state", "team", "project", "milestone", "labels", "parentIssue", "subIssues",
         "relations", "comments", "attachments", "url", "priority", "assignee", "updatedAt", "createdAt", "archivedAt", "sortOrder")
TAGS = ("user", "linear-image", "linear-date", "linear-file", "linear-video", "issue", "project", "document", "team", "details", "summary", "br", "img", "a")

# Linear's own public words: the only values that are kept, and only under these keys
ENTITIES = set(TYPES) | {"IssueDraft", "ProjectDraft", "ProjectUpdate", "Initiative", "InitiativeUpdate", "CustomView", "PullRequest", "Customer", "CustomerNeed",
                         "Template", "Release", "Cycle", "Attachment", "IssueRelation", "ProjectLabel", "Organization"}
STATUS = {"triage", "backlog", "unstarted", "started", "completed", "canceled", "duplicate", "planned", "paused"}
RELATION = {"blocks", "blockedBy", "blocking", "isBlocking", "isBlockedBy", "related", "relatedTo", "isRelatedTo", "duplicate", "duplicateOf", "isDuplicateOf", "isDuplicatedBy", "similar"}
PRIORITY = {"No priority", "None", "Urgent", "High", "Medium", "Low"}
KEPT = {"entityName": ENTITIES, "type": ENTITIES | STATUS | RELATION | {"history", "comment"}, "statusType": STATUS, "stateType": STATUS, "relationType": RELATION,
        "priority": PRIORITY, "priorityLabel": PRIORITY}

# keys an answer is likely to be wrapped in, each a word of the tools' descriptions; and the keys and words this script itself writes
WRAPPERS = {"page", "items", "count", "offset", "nextOffset", "hasMore", "totalCount", "results", "matches", "entities", "issues", "projects", "teams", "users", "labels",
            "documents", "comments", "activity", "entries", "history", "user", "organization", "error", "errors", "message", "id", "name", "url", "trashed"}
OURS = {"complete", "failed", "server", "scope", "revocation", "refresh", "access", "limit_headers", "calls", "what", "tool", "arguments", "milliseconds", "bytes", "status",
        "reason", "code", "answered", "structuredContent", "text", "none", "content", "length", "lines", "json", "shape", "limits", "own_words", "not_asked", "descriptions", "method",
        "list_and_alone_are_the_same", "alone_twice_is_the_same", "ends_in_a_newline", "tags", "<list>", "<keys>", "read write", "image", "audio", "resource", "resource_link", "other",
        "tools/call", "lost", "too long", "not JSON", "refused", "not usable", "error with a null id", "out of time", "the tool failed", "no object", "stopped",
        "nothing to ask about", *TAGS}.union(*KEPT.values())
PATHS = {"", "issue", "project", "document", "team", "profiles", "settings", "view", "overview", "initiative"}  # of an address, before what it names
UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
IDENTIFIER = r"(?:[A-Z]-)?[A-Z][A-Z0-9]{0,9}-\d+"
EMAIL = r"[^\s@<>\"',;:()]+@[^\s@<>\"',;:()]+\.\w+"
DAY = r"\d{4}-\d\d-\d\d"
KIND = re.compile(r"<(uuid|identifier|date-time|date|email|text \d+|url|url linear\.app|url \*\.linear\.app|key \d+|removed)>")


class Real(str):
    """A text out of an answer: it may be sent back in an argument, and is written as its kind."""


def kind(text):
    for name, of in (("uuid", UUID), ("identifier", IDENTIFIER), ("date-time", DAY + r"[T ][\d:.]+(?:Z|[+-][\d:]+)?"), ("date", DAY), ("email", EMAIL)):
        if re.fullmatch(of, text):
            return f"<{name}>"
    if url := re.fullmatch(r"[a-z][a-z0-9+.-]*://([^/?#\s]*)\S*", text, re.I):
        host = url[1].lower()  # what stands before .linear.app may be a workspace's name
        return "<url linear.app>" if host == "linear.app" else "<url *.linear.app>" if host.endswith(".linear.app") else "<url>"
    return f"<text {len(text)}>"

def public(text, key, parent):
    """Whether `text` under `key` is one of Linear's own words."""
    return text in KEPT.get(key, ()) or parent == "priority" and key in ("label", "name") and text in PRIORITY

def strings(value, key="", parent=""):
    """(text, its key, the key above) of every text in an answer, and (key, None, None) of every key."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield k, None, None
            yield from strings(v, k, key)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v, key, parent)
    elif isinstance(value, str):
        yield value, key, parent

def rows(value):
    """The first list of entities in an answer, whatever it is wrapped in."""
    level = [value]
    while level:
        for v in level:
            if isinstance(v, list) and v and all(isinstance(r, dict) for r in v) and {"id", "identifier", "entityName"} & set(v[0]):
                return v
        level = [w for v in level for w in (v.values() if isinstance(v, dict) else v if isinstance(v, list) else ()) if isinstance(w, (dict, list))]
    return []

def real(row, key):
    """The text `row` has under `key`, to be sent back; None when there is none."""
    v = row.get(key) if isinstance(row, dict) else None
    return Real(v) if isinstance(v, str) and v else None

def size(value):
    """How many things a list holds, given as it is or in a window."""
    value = value.get("items") if isinstance(value, dict) else value
    return len(value) if isinstance(value, list) else 0


class Shapes(linear_once.Job):
    seconds = 120
    closing = "Look through the file before you share it."

    def __init__(self, own_words=False):
        super().__init__()
        self.keep = own_words
        self.opening = ("Your browser will open to sign in to Linear. There you pick a workspace; any one will do. This reads from the workspace you pick, keeps no names, "
                        "texts or ids of it, changes nothing in it, and signs out again."
                        + (" It also keeps what Linear's own documentation and refusals say." if own_words else "")
                        + " Linear will ask for reading and writing; allow both.")
        self.out = {"complete": False, "failed": None, "calls": [], "not_asked": 0, "descriptions": {}, "server": {}}
        self.asked = self.replaced = 0
        self.through = False  # every step was taken, so the real values are known that Linear's own words are looked through for
        self.texts, self.names, self.tags, self.public = set(), set(), set(), set(OURS)  # texts and names are what must not be in the file
        tools = {t["name"]: t for t in json.loads(FIXTURE.read_text())["tools"]}
        if not all(tools[t]["annotations"]["readOnlyHint"] is True for t in READ_ONLY):
            raise ValueError("a tool that may write is on the list")
        self.words = set(tools) | WRAPPERS
        self.learn_schema([t["inputSchema"] for t in tools.values()])
        for t in tools.values():  # of the prose only what is written as a field is: `field`, or likeThis
            self.words.update(*(re.findall(of, t.get("description") or "") for of in (r"`([A-Za-z]\w*)`", r"\b[a-z]+[A-Z]\w*\b")))

    def learn_schema(self, value):
        """The names of properties and the fixed values in a JSON schema."""
        if isinstance(value, dict):
            if isinstance(value.get("properties"), dict):
                self.words.update(value["properties"])
            fixed = value.get("enum") if isinstance(value.get("enum"), list) else []
            self.words.update(v for v in [*fixed, value.get("const")] if isinstance(v, str))
        for v in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
            self.learn_schema(v)

    def learn_types(self, value):
        """The names of fields, and the fixed values, in an answer of DescribeEntityTypes."""
        for text, key, _ in strings(value):
            self.words.update([text] if key is None or re.fullmatch(r"[a-z]+[A-Za-z]*", text) else [])
            self.words.update(re.findall(r"([A-Za-z_]\w*)\"?\??\s*:", text) + re.findall(r"[\"']([A-Za-z]\w*)[\"']", text))

    def allowed(self, method, params):
        name = params.get("name") if isinstance(params, dict) else None
        return method == "tools/call" and (name in READ_ONLY or name == NO_TOOL and params.get("arguments") == {})

    # ---------- blanking ----------
    def shape(self, value, key="", parent=""):
        """`value` without what it says: the kind of each text, 0 for a number, two items of a list and its length, and no key that is not a word of Linear's."""
        if isinstance(value, dict):
            out, unknown = {}, 0
            for k, v in value.items():
                if k in self.words:
                    out[k] = self.shape(v, k, key)
                else:
                    unknown += 1
                    if unknown <= 2:
                        out[f"<key {unknown}>"] = self.shape(v, "", key)
            return {**out, **({"<keys>": unknown} if unknown else {})}
        if isinstance(value, list):
            return {"<list>": len(value), "items": [self.shape(v, key, parent) for v in value[:2]]}
        if isinstance(value, str):
            return value if public(value, key, parent) else kind(value)
        return value if value is None or isinstance(value, bool) else 0

    def remember(self, value):
        """Keep, in memory, every real text of an answer: whole, by line, and the names in it."""
        for text, key, parent in strings(value):
            if key is None and text in self.words or key is not None and public(text, key, parent):
                continue
            self.texts.update(t.strip() for t in (text, *text.splitlines()))
            self.tags.update(t for t in TAGS if re.search(rf"<{t}[\s>/]", text))
            for url in re.findall(r"https?://[^\s<>\")]*linear\.app/([^\s<>\")]*)", text):
                self.names.update(set(re.split(r"[/?#=&]", url)) - PATHS)
            self.names.update(i.rpartition("-")[0] for i in re.findall(IDENTIFIER, text))
            if key in ("displayName", "email", "firstName", "lastName", "key", "urlKey", "slug", "slugId"):
                self.names.update((text, *re.split(r"[\s@._-]+", re.sub(r"(@.*)\.\w+$", r"\1", text))))
        for person in self.people(value):
            self.names.update(person["name"].split())

    def people(self, value):
        """Every object with a name that is a person's, or the workspace's."""
        if isinstance(value, dict):
            if isinstance(value.get("name"), str) and ({"displayName", "email", "urlKey"} & set(value) or value.get("entityName") in ("User", "Organization")):
                yield value
        for v in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
            yield from self.people(v)

    def look(self, text):
        """The JSON `text` with what repeats a real one as <removed>: one of 6 characters and more anywhere, 24 characters in a row of any, and
        a name or a key of a team by itself. A word of Linear's or of this script stays, since it says nothing of where it stood."""
        lower = lambda t: t.translate(linear_once.LOWER)
        values = {json.loads(l) for l in re.findall(linear_once.LITERAL, text)}
        fine = {v for v in values if v in self.public or v in self.words or KIND.fullmatch(v)}
        there = "\n".join(map(lower, values - fine))
        real = {lower(t) for t in self.texts | self.names if len(t) >= 6 and re.search(r"\w", t)}
        short = [re.escape(t) for t in (self.names | self.texts) if 2 <= len(t) < 6 and t not in self.words and re.search(r"[^\W\d_]", t)]
        short = re.compile(rf"(?<!\w)(?:{'|'.join(sorted(short, key=len, reverse=True))})(?!\w)") if short else None
        n, words = linear_once.PIECE, self.words
        pieces = {there[i:i + n] for i in range(len(there) - n + 1)}
        hit = {t[i:i + n] for t in real for i in range(len(t) - n + 1) if t[i:i + n] in pieces}
        whole = [t for t in real if t in there]

        def clean(literal):
            value = json.loads(literal[0])
            if value in fine:
                return literal[0]
            low, spans = lower(value), []
            for t in whole:
                at = low.find(t)
                while at >= 0:
                    spans.append((at, at + len(t)))
                    at = low.find(t, at + 1)
            spans += [(i, i + n) for i in range(len(low) - n + 1) if low[i:i + n] in hit]
            spans += [m.span() for m in short.finditer(value)] if short else []
            spans += [m.span() for of in (UUID, IDENTIFIER, EMAIL) for m in re.finditer(of, value)]
            inside = [m.span() for m in re.finditer(r"\w+", value) if m[0] in words]
            spans = [(a, b) for a, b in spans if not any(c <= a and b <= d for c, d in inside)] if spans else []
            value, count = linear_once.cut(value, spans)
            self.replaced += count
            return json.dumps(value)
        return re.sub(linear_once.LITERAL, clean, text)

    def header(self, name, value):
        """A header about limits as it may be written: numbers and little else."""
        return value if re.fullmatch(r"[\d.,;= wq]{1,60}", value) else kind(value)

    def sent(self, value):
        """Arguments as they may be written: what this script says itself, and the kind of what came out of an answer."""
        if isinstance(value, dict):
            self.public.update(value)
            return {k: self.sent(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.sent(v) for v in value]
        if isinstance(value, Real):
            return kind(value)
        self.public.update([value] if isinstance(value, str) else [])
        return value

    # ---------- asking ----------
    def ask(self, what, tool, arguments, own=False):
        """Call a tool and write down the shape of its answer; the answer, or None. `own`: what it says, or how it refuses, is Linear's own words."""
        import fc_linearmcp
        if self.asked >= CALLS or time.monotonic() >= self.server.until:
            self.out["not_asked"] += 1
            return None
        if self.asked:
            time.sleep(PAUSE)
        self.asked += 1
        self.public.add(what)
        entry = {"what": what, "tool": tool, "arguments": self.sent(arguments)}
        self.out["calls"].append(entry)
        raw = value = trouble = None
        try:
            raw = self.server.result(tool, arguments)
            value = fc_linearmcp.data(raw)
        except fc_linearmcp.Trouble as e:
            trouble = e
        blocks = raw.get("content") if raw and isinstance(raw.get("content"), list) else []
        texts = [b["text"] for b in blocks if isinstance(b, dict) and isinstance(b.get("text"), str)]
        if trouble and trouble.reason == "no object" and texts:
            try:  # a list, which `data` does not take
                value = json.loads(texts[0])
            except (ValueError, RecursionError):
                pass
            value = value if isinstance(value, list) else None
        refused = trouble is not None and value is None and trouble.reason != "no object"
        words = tool in ("DescribeEntityTypes", "ReadSkillGuide")
        if not words and not refused:
            self.remember(value if value is not None else texts)
            self.remember([t for t in texts if value is None or not self.parses(t)])
        entry.update(milliseconds=self.server.notes[-1]["milliseconds"], bytes=self.server.came.get("bytes"), status=self.server.came.get("status"),
                     limits={self.name(n): self.header(n, v) for n, v in self.server.now.items()})
        if trouble:
            entry["failed"] = {"reason": trouble.reason, "code": trouble.code}
        entry["answered"] = "none" if raw is None else "structuredContent" if isinstance(raw.get("structuredContent"), dict) else "text"
        entry["content"] = [{"type": t if (t := b.get("type")) in ("text", "image", "audio", "resource", "resource_link") else "other",
                             **({"length": len(b["text"]), "lines": len(b["text"].splitlines()), "json": self.parses(b["text"])} if isinstance(b.get("text"), str) else {})}
                            for b in blocks[:5] if isinstance(b, dict)]
        error = (self.server.answer or {}).get("error") if isinstance(self.server.answer, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        if refused and isinstance(message, str):
            texts = [message]
        if own and self.keep and (refused or words):
            entry["own_words"] = value if value is not None else texts
        elif refused:
            entry["own_words"] = [kind(t) for t in texts[:2]]
        elif value is not None:
            entry["shape"] = self.shape(value)
        return value if not refused else None

    def name(self, header):
        self.public.update([header] if re.fullmatch("[a-z-]{1,60}", header) else [])
        return header if header in self.public else "other"

    def parses(self, text):
        try:
            json.loads(text)
            return True
        except (ValueError, RecursionError):
            return False

    def fields(self, what, tool, names, arguments):
        """Ask for the fields `names` at once and, when that is refused, for each by itself; `arguments(select)` are the call's."""
        out = self.ask(what, tool, arguments({n: True for n in names}))
        if out is None:
            for n in names:
                self.ask(f"{what}: {n} alone", tool, arguments({n: True}))
        return out

    def entity(self, what, type, id, select=None, names=None):
        call = lambda s: {"entities": [{"type": type, "id": id}], **({"selectByType": {type: s}} if s else {})}
        return self.fields(what, "RetrieveEntities", names, call) if names else self.ask(what, "RetrieveEntities", call(select))

    # ---------- what is asked ----------
    def read(self):
        self.teams = self.labels = self.projects = self.issues = self.documents = ()
        self.pages, self.project, self.issue, self.view = [], None, None, {"type": "All"}
        self.server.seconds = 20  # one that hangs leaves time for the rest
        for step in (self.words_of_linear, self.workspace, self.one_project, self.lists_of_issues, self.one_issue, self.refusals, self.filters, self.search):
            try:
                step()
            except Exception as e:  # noqa: BLE001  the rest goes on
                self.public.add(type(e).__name__)
                self.out["calls"].append({"what": "a step of this script", "failed": {"reason": type(e).__name__}})
                self.public.add("a step of this script")
                self.out["not_asked"] += 1
        self.through = True
        self.whole = self.out["complete"] = self.out["not_asked"] == 0

    def words_of_linear(self):
        def describe(types):
            value = self.ask("types: " + ", ".join(types), "DescribeEntityTypes", {"types": types}, own=True)
            answer = self.server.answer if isinstance(self.server.answer, dict) else {}
            self.learn_types([value, [b.get("text") for b in (answer.get("result") or {}).get("content") or [] if isinstance(b, dict)]])
            return json.dumps(answer.get("result") or {}), not self.out["calls"][-1].get("failed", {}).get("reason") in (None, "no object")
        text, failed = describe(list(TYPES))
        if failed:
            text = "".join(describe([t])[0] for t in TYPES)
        named = re.findall(r"\b(?:relations|attachments)\b.{0,120}?(?:List|Entity)<\s*([A-Z]\w+)", text)
        if more := [t for t in dict.fromkeys(named) if t not in TYPES][:4]:
            describe(more)
        self.ask("the guide to filters", "ReadSkillGuide", {"skill": "entity-filtering"}, own=True)

    def refusals(self):
        lost = lambda id: {"entities": [{"type": "Issue", "id": id}]}
        self.ask("an issue that does not exist", "RetrieveEntities", lost("ZZZ-999999"), own=True)
        self.ask("an id that does not exist", "RetrieveEntities", lost("0a0a0a0a-0a0a-4a0a-8a0a-0a0a0a0a0a0a"), own=True)
        self.ask("a field that does not exist", "ListIssues", {"view": {"type": "All"}, "limit": 1, "select": {"noSuchField": True}}, own=True)
        self.ask("a tool that does not exist", NO_TOOL, {}, own=True)

    def workspace(self):
        self.ask("who signed in", "GetCurrentUser", {})
        self.ask("who signed in, with the workspace", "GetCurrentUser", {"select": {"organization": True}})
        self.teams = rows(self.ask("teams", "ListTeams", {"limit": 5}))
        if team := self.first(self.teams, "a team"):
            self.entity("one team with its states", "Team", team, {"issueStates": True})
            self.labels = rows(self.ask("labels of a team, with groups", "ListIssueLabels", {"view": {"type": "Team", "team": {"id": team}}, "includeGroups": True, "limit": 25}))
        self.ask("people", "ListUsers", {"limit": 5})
        self.projects = rows(self.ask("projects", "ListProjects", {"view": {"type": "All"}, "orderBy": "updatedAt", "limit": 10}))

    def first(self, found, what):
        """The id of the first of `found`, or None, written down."""
        id = real(found[0], "id") if found else None
        if not id:
            self.public.add(what)
            self.out["calls"].append({"what": what, "failed": {"reason": "nothing to ask about"}})
        return id

    def one_project(self):
        for p in self.projects[:3]:  # the first with issues
            view = {"type": "Project", "projectId": real(p, "id")}
            self.issues = rows(self.ask("issues of a project, with nothing selected", "ListIssues", {"view": view, "limit": 10}))
            if self.issues:
                self.view, self.project = view, real(p, "id")
                break
        else:
            self.issues = rows(self.ask("issues of no project, with nothing selected", "ListIssues", {"view": self.view, "limit": 10}))
        self.project = self.project or self.first(self.projects, "a project")
        found = []
        if self.project:
            self.entity("one project", "Project", self.project, names=("content", "milestones", "teams", "url"))
            found = rows(self.ask("documents of a project", "ListDocuments", {"parent": {"type": "Project", "id": self.project}, "limit": 5}))
        self.documents = found or rows(self.ask("documents of all", "ListDocuments", {"limit": 5}))
        if doc := self.first(self.documents, "a document"):
            self.entity("one document", "Document", doc, names=("content", "url"))

    def lists_of_issues(self):
        chosen = ("identifier", "description", "labels", "parentIssue", "relations", "updatedAt", "url")
        call = lambda select, **more: {"view": self.view, "limit": 5, "select": select, **more}
        first = self.fields("issues with fields selected", "ListIssues", chosen, call)
        self.pages = list(rows(first))
        self.pages += rows(self.ask("issues with fields selected, the next page", "ListIssues", call({n: True for n in chosen}, skip=5)))
        self.ask("issues with the archived ones, by their last change", "ListIssues", call({"identifier": True, "updatedAt": True, "archivedAt": True}, archiveMode="all", orderBy="updatedAt"))
        rich = rows(self.ask("issues with what hangs on them", "ListIssues", {**call({"comments": True, "subIssues": True, "relations": True}), "limit": 10}))
        score = lambda r: sum(size(r.get(k)) > 0 for k in ("comments", "subIssues", "relations"))
        best = max(rich, key=score, default=None)
        self.issue = real(best, "id") or real(best, "identifier") or self.first(self.issues or self.pages, "an issue")

    def one_issue(self):
        if not self.issue:
            return
        texts = []
        for name in ISSUE:
            got = rows(self.entity(f"one issue: {name}", "Issue", self.issue, {name: True}))
            texts += [got[0].get(name)] if name == "description" and got else []
        got = rows(self.entity("one issue: description, once more", "Issue", self.issue, {"description": True}))
        texts += [got[0].get("description")] if got else []
        self.entity("one issue: its children with fields of their own", "Issue", self.issue, {"subIssues": {"select": {"description": True, "relations": True}}})
        ids = list(dict.fromkeys(i for r in [*self.issues, *self.pages] for i in [real(r, "id")] if i))[:10]
        if ids:
            self.ask("ten issues at once", "RetrieveEntities", {"entities": [{"type": "Issue", "id": i} for i in ids]})
        self.ask("comments of an issue", "QueryIssueActivity", {"issues": [{"id": self.issue}], "include": ["comments"], "limit": 10})
        self.ask("all activity of an issue", "QueryIssueActivity", {"issues": [{"id": self.issue}], "limit": 10})
        listed = [r.get("description") for r in self.pages if self.issue in (r.get("id"), r.get("identifier"))]
        if texts and not listed:  # the chosen issue was on no page with descriptions: another one that was
            other = next((r for r in self.pages if real(r, "id") and r.get("description")), None)
            got = rows(self.entity("another issue: description", "Issue", real(other, "id"), {"description": True})) if other else []
            listed, alone = [other.get("description")] if other else [], [got[0].get("description")] if got else []
        else:
            alone = texts[:1]
        same = lambda pair: pair[0] == pair[1] if len(pair) == 2 and all(isinstance(t, str) for t in pair) else None
        ends = [t.endswith("\n") for t in texts[:1] if isinstance(t, str)]
        self.out["descriptions"] = {"list_and_alone_are_the_same": same(listed[:1] + alone), "alone_twice_is_the_same": same(texts), "ends_in_a_newline": ends[0] if ends else None}

    def filters(self):
        label = next((n for n in (real(r, "name") for r in self.labels) if n), None)
        for what, filter in (("by the type of status", {"statusType": {"$is": "started"}}), ("by the name of a label", label and {"labels": {"$any": [label]}}),
                             ("by parent issue", self.issue and {"parentIssue": {"$is": self.issue}}), ("by the id of the parent issue", self.issue and {"parentIssue": {"id": {"$is": self.issue}}}),
                             ("by last change, a span", {"updatedAt": {"$after": "-P30D"}}), ("by last change, a day", {"updatedAt": {"$after": "2026-12-01"}}),
                             ("by last change, a moment", {"updatedAt": {"$after": "2026-12-01T12:30:00Z"}})):
            if filter:
                self.ask("issues " + what, "ListIssues", {"view": self.view, "limit": 2, "filter": filter})

    def search(self):
        for type, found in (("Document", self.documents), ("Issue", self.issues)):
            title = " ".join((next((t for t in (real(r, "title") for r in found) if t), "") or "").split()[:5])[:200]
            self.ask("a search: " + type, "SearchEntities", {"queries": [Real(title) if title else "plan"], "entityType": type})

    # ---------- the file ----------
    def text(self):
        server, failed = self.out["server"], self.out["failed"]
        server["limit_headers"] = {self.name(n): self.header(n, v) for n, v in server["limit_headers"].items()}
        server["scope"] = server["scope"] if set(server["scope"].split()) <= {"read", "write"} else kind(server["scope"])
        if failed:
            self.public.add(failed["reason"])
            self.out["failed"] = {"reason": failed["reason"], "status": failed.get("status")}
        for call in self.out["calls"] if not self.through else ():
            if "own_words" in call:
                call["own_words"] = ["<removed>"]
        self.out["descriptions"]["tags"] = sorted(self.tags)
        return self.look(super().text())

    def said(self, target):
        calls = [c for c in self.out["calls"] if "tool" in c]
        failed = sum("failed" in c and c["failed"]["reason"] != "no object" for c in calls)
        return (f"Made {len(calls)} calls, {failed} of them refused or failed, and wrote the shapes of the answers to {target}."
                + (f" {self.replaced} places that repeated a real value were replaced by <removed>." if self.replaced else "")
                + ("" if self.whole else f" It ended early: {self.out['failed']['reason']}." if self.out["failed"] else f" {self.out['not_asked']} steps were left out."))


def main(argv):
    flag = "--keep-linears-own-words"
    files = [a for a in argv if a != flag]
    if len(files) != 1 or files[0].startswith("-"):
        sys.exit(f"Name the file to write: python3 scripts/linear_shapes.py [{flag}] <file>")
    linear_once.main(files[0], Shapes(flag in argv))


if __name__ == "__main__":
    main(sys.argv[1:])
