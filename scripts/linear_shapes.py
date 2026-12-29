"""python3 scripts/linear_shapes.py [--keep-linears-own-words] <file>: sign in to Linear in the browser once, call tools that only read, and
write the shapes of their answers to <file> as JSON; then end the sign-in again (linear_once). No name, text or id of the workspace is kept:
a value is written as its kind unless it is a public word of Linear's (`shape`), a refusal keeps only words of the tool definitions and plain
English (`refusal`), and what is left is looked through at the end (`look`). With the flag, Linear's descriptions of its fields and its guide to
filters are kept too, without the real values seen in the run."""
import json, re, sys, time
from pathlib import Path
import linear_once

FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "linear_agent" / "tools-2026-12-28.json"
READ_ONLY = ("GetCurrentUser", "DescribeEntityTypes", "ReadSkillGuide", "ListTeams", "ListUsers", "ListProjects", "ListIssues", "ListIssueLabels",
             "ListDocuments", "RetrieveEntities", "QueryIssueActivity", "SearchEntities")
NO_TOOL = "NoSuchTool"  # called once, to see the refusal
CALLS, PAUSE = 110, 0.25
TYPES = ("Issue", "Project", "Document", "Comment", "IssueLabel", "Team", "WorkflowState", "User", "ProjectMilestone")
ISSUE = ("id", "identifier", "title", "description", "status", "statusType", "state", "team", "project", "milestone", "labels", "parentIssue", "subIssues",
         "relations", "comments", "attachments", "url", "priority", "assignee", "updatedAt", "createdAt", "archivedAt", "sortOrder")
PROJECT = ("content", "milestones", "teams", "url", "slugId", "description", "status", "lead", "targetDate")
DOCUMENT = ("content", "url", "slugId")
LISTED = ("identifier", "description", "labels", "parentIssue", "relations", "updatedAt", "url")
LABEL = ("name", "parent", "isGroup", "groupType", "type", "group")
ASKED = {*ISSUE, *PROJECT, *DOCUMENT, *LISTED, *LABEL, "issue", "relatedIssue", "issueStates", "organization"}
GONE = ("ZZZ-999999", "0a0a0a0a-0a0a-4a0a-8a0a-0a0a0a0a0a0a")  # an issue and an id that nobody has
NOT_ANY = {"$none": lambda v: v, "$nin": lambda v: v, "$notIn": lambda v: v, "$not": lambda v: {"$any": v}, "$isNot": lambda v: v[0]}  # ways "none of these" may be written
HOLDS = ("$contains", "$includes", "$matches", "$search")  # and "this word is in it"; the guide says which there are
NAMING = ("who signed in, with the workspace", "teams", "projects", "labels of a team, with groups", "labels of the workspace", "people")  # the calls that tell the names
# words a refusal is written with; none is likely to be somebody's name
PLAIN = set("""a an and any are as at be been but by can cannot could did do does doesn don either entities entity error exist existing exists expected failed field fields find for
found from given has have in input invalid is isn it its known least match matching method missing more must name named no not of on one only or parameter permission please provide
provided received request requested required resource see seen selection should some such supported t than that the there these this to tool too try type types unable unexpected
unknown unrecognized unsupported use valid value values was were when which with within without you your""".split())
TAGS = ("user", "linear-image", "linear-date", "linear-file", "linear-video", "issue", "project", "document", "team", "details", "summary", "br", "img", "a")

# Linear's own public words: the only values that are kept, and only under these keys
ENTITIES = set(TYPES) | {"IssueDraft", "ProjectDraft", "ProjectUpdate", "Initiative", "InitiativeUpdate", "CustomView", "PullRequest", "Customer", "CustomerNeed",
                         "Template", "Release", "Cycle", "Attachment", "IssueRelation", "ProjectLabel", "Organization"}
STATUS = {"triage", "backlog", "unstarted", "started", "completed", "canceled", "duplicate", "planned", "paused"}
BLOCKER = {"blocks", "blockedby", "blocking", "isblocking", "isblockedby"}
RELATION = BLOCKER | {"related", "relatedto", "isrelatedto", "duplicate", "duplicateof", "duplicatedby", "isduplicateof", "isduplicatedby", "similar"}
PRIORITY = {"No priority", "None", "Urgent", "High", "Medium", "Low"}
KEPT = {"entityName": ENTITIES, "type": ENTITIES | {"history", "comment"}, "priority": PRIORITY, "priorityLabel": PRIORITY}
SPELLED = {"type": STATUS | RELATION, "statusType": STATUS, "stateType": STATUS, "relationType": RELATION, "relation": RELATION}  # kept in any case, also spaced or with _ and -

# keys an answer is likely to be wrapped in, each a word of the tools' descriptions; and the keys and words this script itself writes
WRAPPERS = {"page", "items", "count", "offset", "nextOffset", "hasMore", "totalCount", "results", "matches", "entities", "issues", "projects", "teams", "users", "labels",
            "documents", "comments", "activity", "entries", "history", "user", "organization", "error", "errors", "message", "id", "name", "url", "trashed"}
OURS = {"complete", "failed", "server", "scope", "revocation", "refresh", "access", "limit_headers", "calls", "what", "tool", "arguments", "milliseconds", "bytes", "status",
        "reason", "code", "answered", "structuredContent", "text", "none", "content", "length", "lines", "json", "shape", "limits", "own_words", "not_asked", "descriptions", "method",
        "list_and_alone_are_the_same", "alone_twice_is_the_same", "ends_in_a_newline", "tags", "refusal", "outline", "lacking", "<list>", "<keys>", "read write", "image", "audio", "resource", "resource_link", "other",
        "tools/call", "lost", "too long", "not JSON", "refused", "not usable", "error with a null id", "out of time", "the tool failed", "no object", "stopped",
        "nothing to ask about", *TAGS}.union(*KEPT.values(), *SPELLED.values())
PATHS = {"", "issue", "project", "document", "team", "profile", "profiles", "settings", "view", "overview", "initiative"}  # of an address, before what it names
UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
IDENTIFIER = r"(?:[A-Z]-)?[A-Z][A-Z0-9]{0,9}-\d+"
EMAIL = r"[^\s@<>\"',;:()]+@[^\s@<>\"',;:()]+\.\w+"
DAY = r"\d{4}-\d\d-\d\d"
MOMENT = DAY + r"(?:[T ]\d\d:[\d:.]+(?:Z|[+-]\d\d:?\d\d)?)?"
URL = r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s<>\"')\]]+"
KIND = re.compile(r"<(uuid|identifier|email|text \d+|url|url \*\.linear\.app|key \d+|removed)>|linear\.app(/(\*|<identifier>|issue|project|document|team|profile|view))*(\?\*)?(#\*)?|"
                  + MOMENT.replace(r"\d", "9"))
PARTS = re.compile("|".join((URL, UUID, EMAIL, rf"\b{MOMENT}\b", rf"\b{IDENTIFIER}\b")))  # what has a kind inside a longer text


class Real(str):
    """A text out of an answer: it may be sent back in an argument, and is written as its kind."""


def kind(text):
    for name, of in (("<uuid>", UUID), ("<identifier>", IDENTIFIER), (re.sub(r"\d", "9", text), MOMENT), ("<email>", EMAIL)):
        if re.fullmatch(of, text):
            return name
    if url := re.fullmatch(r"[a-z][a-z0-9+.-]*://([^/?#\s]*)([^?#\s]*)(\?[^#\s]*)?(#\S*)?", text, re.I):
        host, path = url[1].lower(), url[2].split("/")[1:]
        if host != "linear.app":  # what stands before .linear.app may be a workspace's name
            return "<url *.linear.app>" if host.endswith(".linear.app") else "<url>"
        return host + "".join("/" + ("<identifier>" if re.fullmatch(IDENTIFIER, p) else p if i == 1 and p in ("issue", "project", "document", "team", "profile", "view") else "*")
                              for i, p in enumerate(path)) + ("?*" if url[3] else "") + ("#*" if url[4] else "")
    return f"<text {len(text)}>"

def spelled(text):
    return re.sub("[ _-]", "", text).lower()

def public(text, key, parent):
    """Whether `text` under `key` is one of Linear's own words."""
    return text in KEPT.get(key, ()) or spelled(text) in SPELLED.get(key, ()) or parent == "priority" and key in ("label", "name") and text in PRIORITY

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

def pairs(text):
    """(key, value) of each `key: value` and key="value" in a prose answer, and of each id, identifier and address that stands without a key; in its order."""
    taken = []
    for m in re.finditer(rf"""[\"'`*]*\b(\w+)[\"'`*]*\s*[:=][ \t]*(?:"([^"\n]*)"|'([^'\n]*)'|({URL}|[^\n|<>]+))|{PARTS.pattern}""", text):
        if m[1]:
            value = (m[2] or m[3] or m[4] or "").strip(" \t,;*`\"'")
            taken.append((m[1], value))
            inner = [i for i in PARTS.findall(value)] if not PARTS.fullmatch(value) else []
            taken += [(None, i[0] if isinstance(i, tuple) else i) for i in inner]
        else:
            taken.append((None, m[0]))
    return [(k or ("id" if re.fullmatch(UUID, v) else "identifier" if re.fullmatch(IDENTIFIER, v) else "url" if "://" in v else ""), v) for k, v in taken]

def rows_of_text(texts):
    """What of a prose answer the next calls need: a row for each id or identifier, with the title, name and address that follow it."""
    out = []
    for key, value in (p for t in texts for p in pairs(t)):
        if key in ("id", "identifier", "title", "name", "url", "slugId", "status", "description") and value:
            if not out or key in out[-1]:
                out.append({})
            out[-1][key] = value
    found = [r for r in out if "identifier" in r] or [r for r in out if "id" in r]
    return [{"id": r.get("identifier"), **r} for r in found]

def real(row, key):
    """The text `row` has under `key`, to be sent back; None when there is none."""
    v = row.get(key) if isinstance(row, dict) else None
    return Real(v) if isinstance(v, str) and v else None

def slug(row):
    """What names a project or a document in an address: its slugId, else the end of its url."""
    return real(row, "slugId") or (Real(real(row, "url").rstrip("/").rpartition("/")[2]) if real(row, "url") else None)

def size(value):
    """How many things a list holds, given as it is or in a window."""
    value = value.get("items") if isinstance(value, dict) else value
    return len(value) if isinstance(value, list) else 0


class Shapes(linear_once.Job):
    seconds = 240
    closing = "Look through the file before you share it."

    def __init__(self, own_words=False):
        super().__init__()
        self.keep = own_words
        self.opening = ("Your browser will open to sign in to Linear. There you pick a workspace: best one with a project that has a document, and tickets with sub-tickets, comments, "
                        "labels and a blocker, and a milestone and a label group if there is one. This reads from the workspace you pick, keeps no names, texts or ids of it, "
                        "changes nothing there, and signs out again."
                        + (" It also keeps Linear's own descriptions of its fields and its guide to filters." if own_words else "")
                        + " Linear will ask for reading and writing; allow both.")
        self.out = {"complete": False, "failed": None, "calls": [], "not_asked": 0, "lacking": [], "descriptions": {}, "server": {}}
        self.asked = self.replaced = 0
        self.through = False  # nothing was left out and the calls that tell names were answered: the real values are known that Linear's words are looked through for
        self.fields, self.refused = set(), []  # the names of fields in DescribeEntityTypes; and (entry, texts) of each refusal, written only by `text`
        self.texts, self.names, self.tags, self.public = set(), set(), set(), set(OURS)  # texts and names are what must not be in the file
        tools = {t["name"]: t for t in json.loads(FIXTURE.read_text())["tools"]}
        if not all(tools[t]["annotations"]["readOnlyHint"] is True for t in READ_ONLY):
            raise ValueError("a tool that may write is on the list")
        self.words = set(tools) | WRAPPERS | ASKED
        self.english = PLAIN | {"noSuchField", NO_TOOL} | {w for text, _, _ in strings(list(tools.values())) for w in re.findall(r"[^\W\d]\w*", text)}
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

    def learn_types(self, texts):
        """The names of fields in what DescribeEntityTypes says: `name:` and `name?:` where a property stands."""
        for text in texts:
            self.fields.update(re.findall(r"(?:^|[{;,])[ \t]*(?:readonly )?[\"']?([a-z]\w*)[\"']?\??:", text, re.M))
            if self.parses(text):  # there a property may be an object of its own
                self.fields.update(re.findall(r'"name": "([a-z]\w*)"', text))

    def allowed(self, method, params):
        name = params.get("name") if isinstance(params, dict) else None
        return method == "tools/call" and (name in READ_ONLY or name == NO_TOOL and params.get("arguments") == {})

    # ---------- blanking ----------
    def shape(self, value, key="", parent=""):
        """`value` without what it says: the kind of each text, 0 for a number, two items of a list and its length, and no key that is not a word of Linear's."""
        if isinstance(value, dict):
            out, unknown = {}, 0
            for k, v in value.items():
                if k in self.words or k in self.fields:
                    out[k] = self.shape(v, k, key)
                else:
                    unknown += 1
                    if unknown <= 2:
                        out[f"<key {unknown}>"] = self.shape(v, "", key)
            return {**out, **({"<keys>": unknown} if unknown else {})}
        if isinstance(value, list):
            return {"<list>": len(value), "items": [self.shape(v, key, parent) for v in value[:2]]}
        if isinstance(value, str):
            if public(value, key, parent):
                self.public.add(value)
                return value
            return kind(value)
        return value if value is None or isinstance(value, bool) else 0

    def outline(self, text):
        """The lines of a prose answer: their indentation, the keys that are known, and the kinds of the rest."""
        def rest(value, key=""):
            value, quoted = value.strip(), re.fullmatch(r"([\"'`*]*)(.*?)([\"'`*,;]*)", value.strip())
            if quoted[2] in ("", "true", "false", "null") or public(quoted[2], key, "") or re.fullmatch(r"[^\w<>]{1,4}", value):
                return value
            if re.fullmatch(r"-?[\d.,]+", quoted[2]):
                return "0"
            out, end = "", 0
            for m in [*PARTS.finditer(value), None]:
                between = value[end:m.start() if m else None]
                out += between if re.fullmatch(r"[^\w<>]{0,4}", between) else f"<text {len(between)}>"
                out, end = (out + kind(m[0]), m.end()) if m else (out, end)
            return out
        def line(text):
            lead = re.match(r"\s*(?:(?:[-*>]|#+|\d+\.)\s+)?", text)[0]
            text = text[len(lead):]
            if tag := re.fullmatch(r"<(/?)([\w-]+)((?:\s+[\w-]+=\"[^\"]*\")*)\s*(/?)>", text):
                name = tag[2] if tag[2] in self.words or tag[2] in TAGS else "tag"
                return lead + f"<{tag[1]}{name}" + "".join(f" {k if k in self.words or k in self.fields else 'key'}={rest(v, k)}" for k, v in re.findall(r'([\w-]+)="([^"]*)"', tag[3])) + f"{tag[4]}>"
            if text.startswith("|"):
                return lead + "|".join(c if c in self.words else rest(c) for c in (c.strip() for c in text.split("|")))
            if pair := re.match(r"([\"'`*]*)(\w[\w ]*?)([\"'`*]*:[\"'`*]*)(?=\s|$)(.*)", text):
                known = pair[2] in self.words or pair[2] in self.fields
                return lead + pair[1] + (pair[2] if known else "<key>") + pair[3] + " " * bool(pair[4]) + rest(pair[4], pair[2] if known else "")
            return lead + rest(text)
        return [line(t) for t in text.splitlines()[:60]]

    def refusal(self, text):
        """What Linear said to a request it refused, in its order and punctuation: only words of the tool definitions and plain English stay."""
        def word(m):
            w, before = m[0], text[:m.start()].rstrip(" \"'`")
            if w == "<removed>":
                return "<word>"
            if PARTS.fullmatch(w):
                return w if w in GONE else kind(w)
            if w.isdigit():
                return "<number>"
            starts = not before or before[-1] in ".!?\n"
            return w if w in self.english or w in self.words or w in self.fields or starts and w.lower() in self.english else "<word>"
        return re.sub(rf"<removed>|{PARTS.pattern}|\w+", word, text)

    def remember_prose(self, text):
        """The values in a prose answer, which have no keys of their own to tell them by."""
        known = lambda t: t in self.words or t in self.fields or t in self.public
        for key, value in pairs(text):
            if not public(value, key, "") and not known(value):
                self.remember({key: value})
        for line in text.splitlines():
            if self.outline(line) != [line]:  # else nothing in it is real
                self.remember([line])
                self.texts.update(t for t in (m.strip(" \t-*#>") for m in re.split(r"</?[\w-]+|[\w-]+=|[:|()\[\]\"<>=,;]|\s-\s", line)) if not known(t))

    def remember(self, value):
        """Keep, in memory, every real text of an answer: whole, by line, and the names in it."""
        for text, key, parent in strings(value):
            if key is None and (text in self.words or text in self.fields) or key is not None and public(text, key, parent):
                continue
            self.texts.update(t.strip() for t in (text, *text.splitlines()))
            self.tags.update(t for t in TAGS if re.search(rf"<{t}[\s>/]", text))
            for url in re.findall(r"https?://[^\s<>\")]*linear\.app/([^\s<>\")]*)", text):
                self.names.update(set(re.split(r"[/?#=&]", url)) - PATHS)
            self.names.update(i.rpartition("-")[0] for i in re.findall(IDENTIFIER, text))
            if key in ("displayName", "email", "firstName", "lastName", "key", "urlKey", "slug", "slugId"):
                self.names.update((text, *re.split(r"[\s@._-]+", re.sub(r"(@.*)\.\w+$", r"\1", text))))
            if key in ("name", "title"):  # of these also each word that is not one the tool definitions are written with
                self.names.update(w for w in re.findall(r"\w{3,}", text) if not {w, w.lower()} & self.english)
        for person in self.people(value):
            self.names.update(person["name"].split())

    def people(self, value):
        """Every object with a name that is a person's, or the workspace's."""
        if isinstance(value, dict):
            if isinstance(value.get("name"), str) and ({"displayName", "email", "urlKey"} & set(value) or value.get("entityName") in ("User", "Organization")):
                yield value
        for v in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
            yield from self.people(v)

    def look(self, text, refusals):
        """The JSON `text` with what repeats a real one as <removed>, in any case: one of 6 characters and more anywhere, 24 characters in a row of
        any, and a shorter one by itself. A word of Linear's or of this script stays, since it says nothing of where it stood. What it
        holds as "refusal N" becomes the Nth of `refusals`, in which a word stays only when no real value is called so."""
        lower = lambda t: t.translate(linear_once.LOWER)
        every = {lower(t) for t in self.texts | self.names if t}
        dropped = {f for f in self.fields - self.words if lower(f) in every}  # a field that is called as something real is
        words = (self.words | self.fields) - dropped
        values = {json.loads(l) for l in re.findall(linear_once.LITERAL, text)}
        slots = {f"refusal {i}": t for i, t in enumerate(refusals)}
        fine = {v for v in values if v in self.public or v in words or KIND.fullmatch(v) or v in slots}
        there = "\n".join(map(lower, [*(values - fine), *refusals]))
        real = {t for t in every if len(t) >= 6 and re.search(r"\w", t)}
        n = linear_once.PIECE
        pieces = {there[i:i + n] for i in range(len(there) - n + 1)}
        hit = {t[i:i + n] for t in real for i in range(len(t) - n + 1) if t[i:i + n] in pieces}
        whole = [t for t in real if t in there]
        short = sorted((t for t in every if 2 <= len(t) < 6 and t not in PLAIN and re.search(r"[^\W\d_]", t)), key=len, reverse=True)
        short = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, short))})(?!\w)", re.I) if short else None

        def cleaned(value, stays):
            low, spans = lower(value), []
            for t in whole:
                at = low.find(t)
                while at >= 0:
                    spans.append((at, at + len(t)))
                    at = low.find(t, at + 1)
            spans += [(i, i + n) for i in range(len(low) - n + 1) if low[i:i + n] in hit]
            spans += [m.span() for m in short.finditer(value)] if short else []
            inside = [m.span() for m in re.finditer(r"<(?:text \d+|key|uuid|identifier|email|url)>|\w+", value) if m[0][0] == "<" or m[0] in stays]
            spans = [(a, b) for a, b in spans if not any(c <= a and b <= d for c, d in inside)] if spans else []
            spans += [m.span() for of in (UUID, IDENTIFIER, EMAIL) for m in re.finditer(of, value) if m[0] not in GONE]
            value, count = linear_once.cut(value, spans)
            self.replaced += count
            return value

        def clean(literal):
            value = json.loads(literal[0])
            if value in slots:
                return json.dumps(self.refusal(cleaned(slots[value], ENTITIES)))
            return literal[0] if value in fine else json.dumps(cleaned(value, words))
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
    def ask(self, what, tool, arguments):
        """Call a tool and write down the shape of its answer; the answer, of prose the rows in it, or None."""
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
            self.remember(value)
            for t in texts:
                if value is None or not self.parses(t):
                    self.remember_prose(t)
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
        if refused:
            self.refused.append((entry, [t[:2000] for t in ([message] if isinstance(message, str) else texts)[:2]]))
            return None
        if words and self.keep:
            entry["own_words"] = value if value is not None else texts
        elif value is not None:
            entry["shape"] = self.shape(value)
        elif not words:
            entry["outline"] = [self.outline(t) for t in texts[:2]]
        return value if value is not None or words else {"items": rows_of_text(texts)}

    def name(self, header):
        self.public.update([header] if re.fullmatch("[a-z-]{1,60}", header) else [])
        return header if header in self.public else "other"

    def parses(self, text):
        try:
            json.loads(text)
            return True
        except (ValueError, RecursionError):
            return False

    def select(self, what, tool, names, arguments):
        """Ask for the fields `names` at once; when that is refused, for those Linear describes, and then for each by itself. `arguments(select)` are the call's."""
        out = self.ask(what, tool, arguments({n: True for n in names}))
        known = [n for n in names if n in self.fields]
        if out is None and known and len(known) < len(names):
            out = self.ask(what + ", those that are described", tool, arguments({n: True for n in known}))
        if out is None:
            for n in names:
                self.ask(f"{what}: {n} alone", tool, arguments({n: True}))
        return out

    def entity(self, what, type, id, select=None, names=None):
        call = lambda s: {"entities": [{"type": type, "id": id}], **({"selectByType": {type: s}} if s else {})}
        return self.select(what, "RetrieveEntities", names, call) if names else self.ask(what, "RetrieveEntities", call(select))

    def lack(self, what):
        """Write down that the workspace showed no `what`, so that something could not be asked."""
        if what not in self.out["lacking"]:
            self.public.add(what)
            self.out["lacking"].append(what)

    def first(self, found, what):
        """The id of the first of `found`, or None, written down."""
        id = (real(found[0], "id") or real(found[0], "identifier")) if found else None
        if not id:
            self.lack(what)
        return id

    # ---------- what is asked, what matters most first ----------
    def read(self):
        self.projects = self.issues = self.documents = self.teams = self.rich = ()
        self.texts_alone = []
        self.pages, self.project, self.issue, self.child, self.view, self.guide = [], None, None, None, {"type": "All"}, ""
        self.server.seconds = 20  # one that hangs leaves time for the rest
        for step in (self.words_of_linear, self.where, self.tickets, self.lists_of_tickets, self.refusals, self.filters, self.project_and_document, self.labels, self.activity,
                     self.search, self.people_there):
            try:
                step()
            except Exception as e:  # noqa: BLE001  the rest goes on
                self.public.update((type(e).__name__, "a step of this script"))
                self.out["calls"].append({"what": "a step of this script", "failed": {"reason": type(e).__name__}})
                self.out["not_asked"] += 1
        answered = {c["what"] for c in self.out["calls"] if "answered" in c and "failed" not in c or c.get("failed", {}).get("reason") == "no object"}
        silent = {n for n in NAMING if n != "labels of a team, with groups" or "a team" not in self.out["lacking"]} - answered
        self.through = self.out["not_asked"] == 0 and not silent
        for n in sorted(silent):  # without it Linear's own words are taken out: the run is not whole
            self.lack(f"an answer about {n}")
        self.whole = self.out["complete"] = self.out["not_asked"] == 0 and not self.out["lacking"]

    def said_now(self):
        """The texts of the last answer, as they came."""
        result = (self.server.answer or {}).get("result") if isinstance(self.server.answer, dict) else None
        result = result if isinstance(result, dict) else {}
        texts = [b["text"] for b in result.get("content") or [] if isinstance(b, dict) and isinstance(b.get("text"), str)]
        return [json.dumps(json.loads(t), indent=1) if self.parses(t) else t for t in texts] + ([json.dumps(result["structuredContent"], indent=1)] if "structuredContent" in result else [])

    def words_of_linear(self):
        known = lambda t: t in ENTITIES or t in self.words
        def describe(what, types):
            self.ask(what, "DescribeEntityTypes", {"types": [t if known(t) else Real(t) for t in types]})
            said = [] if "content" in self.out["calls"][-1] and self.refused and self.refused[-1][0] is self.out["calls"][-1] else self.said_now()
            self.learn_types(said)
            return "\n".join(said)
        text = describe("types", list(TYPES)) or "\n".join(describe("type " + t, [t]) for t in TYPES)
        named = re.findall(r"\b(?:relations|attachments)\b.{0,120}?(?:List|Entity)<\s*([A-Z]\w+)", text)
        if more := [t for t in dict.fromkeys(named) if t not in TYPES][:4]:
            describe("the types of relations and attachments", more)
        self.ask("the guide to filters", "ReadSkillGuide", {"skill": "entity-filtering"})
        self.guide = "\n".join(self.said_now())

    def where(self):
        """The project and the ticket that are asked about: the ones with the most to see."""
        self.teams = rows(self.ask("teams", "ListTeams", {"limit": 50}))
        self.projects = rows(self.ask("projects", "ListProjects", {"view": {"type": "All"}, "orderBy": "updatedAt", "limit": 50}))
        self.project = self.first(self.projects, "a project")
        for p in self.projects[:3]:  # the first with tickets
            view = {"type": "Project", "projectId": real(p, "id")}
            if found := rows(self.ask("issues of a project, with nothing selected", "ListIssues", {"view": view, "limit": 10})):
                self.view, self.project, self.issues = view, real(p, "id"), found
                break
        else:
            self.issues = rows(self.ask("issues of no project, with nothing selected", "ListIssues", {"view": self.view, "limit": 10}))
        answer = self.ask("issues with what hangs on them", "ListIssues", {"view": self.view, "limit": 25, "select": {n: True for n in ("identifier", "comments", "subIssues", "relations", "labels")}})
        rich = self.rich = rows(answer)
        blocker = lambda r: any(spelled(t) in BLOCKER for t, k, _ in strings(r.get("relations")) if k in SPELLED)
        has = {"a ticket with sub-tickets": lambda r: size(r.get("subIssues")), "a ticket with comments": lambda r: size(r.get("comments")),
               "a ticket with labels": lambda r: size(r.get("labels")), "a ticket with a blocker": blocker}
        if rich and any(isinstance(r.get("comments"), (list, dict)) for r in rich):  # a prose answer does not tell
            for what, of in has.items():
                if not any(of(r) for r in rich):
                    self.lack(what)
        best = max(rich, key=lambda r: sum(bool(of(r)) for of in has.values()), default=None)
        self.issue = real(best, "id") or self.first(rich or self.issues, "a ticket")
        self.identifier = real(best, "identifier") or next((i for i in (real(r, "identifier") for r in self.issues) if i), None)
        parent = next((r for r in rich if size(r.get("subIssues"))), {})
        self.child = next((i for r in rows(parent.get("subIssues")) for i in [real(r, "id")] if i), None)

    def tickets(self):
        if not self.issue:
            return
        one = lambda what, select, id=self.issue: self.entity("one issue: " + what, "Issue", id, select)
        if self.identifier:
            self.entity("one issue by its identifier", "Issue", self.identifier, {"id": True, "identifier": True})
        other = {n: True for n in ("identifier", "status", "statusType", "labels", "parentIssue")}
        if one("relations with the other issue", {"relations": {"select": {"type": True, "issue": {"select": other}}}}) is None:
            one("relations with the other issue, by another name", {"relations": {"select": {"type": True, "relatedIssue": {"select": other}}}})
        one("two parents up", {"parentIssue": {"select": {"identifier": True, "parentIssue": {"select": {"identifier": True, "status": True}}}}}, self.child or self.issue)
        one("its children with fields of their own", {"subIssues": {"select": {"identifier": True, "description": True, "relations": True}}})
        for name in ("subIssues", "comments", "relations"):
            one(f"a window of its {name}", {name: {"offset": 0, "limit": 1}})
        for name in ISSUE:
            got = rows(one(name, {name: True}))
            self.texts_alone += [got[0].get(name)] if name == "description" and got else []
        got = rows(one("description, once more", {"description": True}))
        self.texts_alone += [got[0].get("description")] if got else []

    def lists_of_tickets(self):
        call = lambda select, **more: {"view": self.view, "limit": 5, "select": select, **more}
        self.pages = list(rows(self.select("issues with fields selected", "ListIssues", LISTED, call)))
        self.pages += rows(self.ask("issues with fields selected, the next page", "ListIssues", call({n: True for n in LISTED}, skip=5)))
        self.ask("issues with the archived ones, by their last change", "ListIssues", call({"identifier": True, "updatedAt": True, "archivedAt": True}, archiveMode="all", orderBy="updatedAt"))
        ids = list(dict.fromkeys(i for r in [*self.issues, *self.pages] for i in [real(r, "id")] if i))[:10]
        if ids:
            self.ask("ten issues at once", "RetrieveEntities", {"entities": [{"type": "Issue", "id": i} for i in ids]})
        texts = self.texts_alone
        listed, alone = [r.get("description") for r in self.pages if self.issue in (r.get("id"), r.get("identifier"))], texts[:1]
        if texts and not listed:  # the chosen ticket was on no page with descriptions: another one that was
            other = next((r for r in self.pages if real(r, "id") and r.get("description")), None)
            got = rows(self.entity("another issue: description", "Issue", real(other, "id"), {"description": True})) if other else []
            listed, alone = [other.get("description")] if other else [], [got[0].get("description")] if got else []
        same = lambda pair: pair[0] == pair[1] if len(pair) == 2 and all(isinstance(t, str) for t in pair) else None
        ends = [t.endswith("\n") for t in texts[:1] if isinstance(t, str)]
        self.out["descriptions"] = {"list_and_alone_are_the_same": same(listed[:1] + alone), "alone_twice_is_the_same": same(texts), "ends_in_a_newline": ends[0] if ends else None}

    def refusals(self):
        for what, id in zip(("an issue that does not exist", "an id that does not exist"), GONE):
            self.ask(what, "RetrieveEntities", {"entities": [{"type": "Issue", "id": id}]})
        self.ask("a field that does not exist", "ListIssues", {"view": {"type": "All"}, "limit": 1, "select": {"noSuchField": True}})
        self.ask("a tool that does not exist", NO_TOOL, {})

    def filters(self):
        every = [*self.issues, *self.pages, *self.rich]
        label = next((n for r in rows([r.get("labels") for r in every]) for n in [real(r, "name")] if n), None)
        status = next((n for n in (real(r, "status") for r in every) if n), None)
        word = next((Real(w[0]) for r in every if real(r, "description") for w in [re.search(r"[^\W\d_]{5,}", r["description"])] if w), None)
        there = lambda ways: [w for w in ways if re.search(re.escape(w) + r"\b", self.guide)] or list(ways)
        done = ["completed", "canceled"]
        for what, filter in (("by the type of status", {"statusType": {"$is": "started"}}), *((f"not completed or canceled, {w}", {"statusType": {w: NOT_ANY[w](done)}}) for w in there(NOT_ANY)[:3]),
                             ("by the name of a status", status and {"status": {"$is": status}}), ("by the name of a label", label and {"labels": {"$any": [label]}}),
                             *((f"by a word in the description, {w}", word and {"description": {w: word}}) for w in there(HOLDS)[:2]),
                             ("by parent issue", self.issue and {"parentIssue": {"$is": self.issue}}), ("by the id of the parent issue", self.issue and {"parentIssue": {"id": {"$is": self.issue}}}),
                             ("by last change, a span", {"updatedAt": {"$after": "-P30D"}}), ("by last change, a day", {"updatedAt": {"$after": "2026-12-01"}}),
                             ("by last change, a moment", {"updatedAt": {"$after": "2026-12-01T12:30:00Z"}})):
            if filter:
                self.ask("issues " + what, "ListIssues", {"view": self.view, "limit": 2, "filter": filter})
            else:
                self.lack("a value to filter by " + what.partition("by ")[2].partition(",")[0])

    def project_and_document(self):
        if self.project:
            got = rows(self.entity("one project", "Project", self.project, names=PROJECT)) or [{}]
            row = {**self.projects[0], **got[0]} if self.projects and self.projects[0].get("id") == self.project else got[0]
            if "milestones" in row and not size(row["milestones"]):
                self.lack("a milestone")
            self.named("project", "Project", row)
            for what, key, value in (("projects by name", "name", real(row, "name") or next((real(p, "name") for p in self.projects if p.get("id") == self.project), None)), ("projects by slug", "slugId", slug(row))):
                if value:
                    self.ask(what, "ListProjects", {"view": {"type": "All"}, "limit": 2, "filter": {key: {"$is": value}}})
                    self.ask(what + ", searched", "SearchEntities", {"queries": [Real(" ".join(value.split()[:5])[:200])], "entityType": "Project"})
            self.documents = rows(self.ask("documents of a project, with their text", "ListDocuments", {"parent": {"type": "Project", "id": self.project}, "limit": 5, "select": {"content": True}}))
        if not self.documents:
            self.lack("a project with a document")
        self.documents = self.documents or rows(self.ask("documents of all", "ListDocuments", {"limit": 5}))
        if doc := self.first(self.documents, "a document"):
            self.named("document", "Document", (rows(self.entity("one document", "Document", doc, names=DOCUMENT)) or [{}])[0])

    def named(self, what, type, row):
        """Ask for the project or document `row` by its address and by its slug."""
        for by, id in (("address", real(row, "url")), ("slug", slug(row))):
            if id:
                self.entity(f"one {what} by its {by}", type, id, {"url": True})
            else:
                self.lack(f"the {by} of a {what}")

    def labels(self):
        found = []
        if team := self.first(self.teams, "a team"):
            found += rows(self.ask("labels of a team, with groups", "ListIssueLabels", {"view": {"type": "Team", "team": {"id": team}}, "includeGroups": True, "limit": 50}))
        call = lambda select: {"includeGroups": True, "limit": 50, "select": select}
        found += rows(self.ask("labels of the workspace", "ListIssueLabels", {"includeGroups": True, "limit": 50}))
        found += rows(self.select("labels with their parent and kind of group", "ListIssueLabels", LABEL, call))
        told = [r for r in found if {"isGroup", "parent", "group"} & set(r)]
        if not found or told and not any(r.get("isGroup") or r.get("parent") or r.get("group") for r in told):
            self.lack("a label group")
        if team:
            self.entity("one team with its states", "Team", team, {"issueStates": True})

    def activity(self):
        if self.issue:
            self.ask("comments of an issue", "QueryIssueActivity", {"issues": [{"id": self.issue}], "include": ["comments"], "limit": 10})
            self.ask("all activity of an issue", "QueryIssueActivity", {"issues": [{"id": self.issue}], "limit": 10})

    def search(self):
        for type, found in (("Document", self.documents), ("Issue", self.issues)):
            title = " ".join((next((t for t in (real(r, "title") for r in found) if t), "") or "").split()[:5])[:200]
            self.ask("a search: " + type, "SearchEntities", {"queries": [Real(title) if title else "plan"], "entityType": type})

    def people_there(self):
        for select in ({"name": True, "email": True, "organization": True}, {"organization": True}):  # one field it does not know refuses all
            if self.ask("who signed in, with the workspace", "GetCurrentUser", {"select": select}):
                break
        self.ask("who signed in", "GetCurrentUser", {})
        self.ask("people", "ListUsers", {"limit": 250})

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
        said = []
        for call, texts in self.refused:
            call["refusal"] = [f"refusal {len(said) + i}" for i in range(len(texts))] if self.through else ["<removed>"]
            said += texts if self.through else []
        self.out["descriptions"]["tags"] = sorted(self.tags)
        return self.look(super().text(), said)

    def said(self, target):
        calls = [c for c in self.out["calls"] if "tool" in c]
        failed = sum("failed" in c and c["failed"]["reason"] != "no object" for c in calls)
        return (f"Made {len(calls)} calls, {failed} of them refused or failed, and wrote the shapes of the answers to {target}."
                + (f" {self.replaced} places that repeated a real value were replaced by <removed>." if self.replaced else "")
                + ("" if self.whole else f" It ended early: {self.out['failed']['reason']}." if self.out["failed"] else (f" {self.out['not_asked']} steps were left out." if self.out["not_asked"] else "")
                   + (f" Not everything could be asked, because the workspace has none of these or did not show them: {', '.join(self.out['lacking'])}." if self.out["lacking"] else "")))


def main(argv):
    flag = "--keep-linears-own-words"
    files = [a for a in argv if a != flag]
    if len(files) != 1 or files[0].startswith("-"):
        sys.exit(f"Name the file to write: python3 scripts/linear_shapes.py [{flag}] <file>")
    linear_once.main(files[0], Shapes(flag in argv))


if __name__ == "__main__":
    main(sys.argv[1:])
