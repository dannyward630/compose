"""`compose artifacts`: the links a person may want beside a manager's work, for a host's panel: the Figma file on record, and the Figma,
Linear, GitHub and document links in a project's synced tickets and in what a manager and its person wrote to each other.

Nothing is opened, fetched or asked of a model. The PRs, the stories and the feature are left to `fleet`. A conversation can be hundreds of
megabytes, so what was found and how far was read is kept in ~/.compose/artifacts, one private file for each, and only new lines are read."""
import contextlib, json, os, re, time, urllib.parse
from pathlib import Path
from types import SimpleNamespace

import fc_core, fc_fleetview, fc_framelink, fc_sessions, fc_tasks, fc_transcript, fc_usage

FIRST = 20 << 20  # bytes of a conversation's end that the first read takes
UNUSED = 14 * 86400  # seconds after which a link, or a file of what was read, goes
TITLE_CHARS = 200

LINK = re.compile(r"(?:\[([^\[\]\n]*)\]\(<?)?(?<![A-Za-z0-9])(https://[^\s<>\"'`()\[\]{}|\\*]+)")
FIGMA = re.compile(r"/(design|board|slides)/([A-Za-z0-9]+)(/branch/[A-Za-z0-9]+)?(?:/([^/]*))?/?")
NODE = re.compile(r"(?:^|[&;])node-id=(I?\d+-\d+(?:;\d+-\d+)*)(?:&|$)")
LINEAR = re.compile(r"/([\w-]+)/(?:(issue)/([A-Za-z][A-Za-z0-9]*-\d+)(?:/([^/]*))?|(project|document)/((?:([\w%-]*)-)?([0-9a-f]{12})))(?:/.*)?")
GITHUB = re.compile(r"/([\w.-]+)/([\w.-]+)/(pull|issues)/(\d+)(?:/.*)?")
NOTION = re.compile(r"/(?:[\w-]+/)?(?:([^/]*)-)?([0-9a-f]{32})/?")
GOOGLE = re.compile(r"/(document|spreadsheets|presentation)/(?:u/\d+/)?d/([\w-]{20,})(?:/.*)?")
GOOGLE_NAMES = {"document": "Google Doc", "spreadsheets": "Google Sheet", "presentation": "Google Slides"}
PLAIN = re.compile(r"Figma file|Linear project|Linear document|Notion page|Google (?:Doc|Sheet|Slides)|[A-Z][A-Z0-9]*-\d+|[\w.-]+#\d+")  # a title that says only what the link is

LOGS = {"claude": ".claude/projects/*/{}.jsonl", "pi": ".pi/agent/sessions/*/*_{}.jsonl", "codex": ".codex/sessions/*/*/*/rollout-*-{}.jsonl"}
TYPED_BY_COMPOSE = ("compose: ", "compose updated")  # into a manager's pane, as the person would
REMINDER = re.compile(r"<system-reminder>.*?(?:</system-reminder>|\Z)", re.S)


def _known(url):
    """(kind, identity, the name in the address, a plain name, the address to keep) of a link of a known kind, else None."""
    try:
        at = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    host, path = at.netloc.lower(), at.path  # the whole netloc: one with a user or a port is another host
    if host in ("figma.com", "www.figma.com") and (m := FIGMA.fullmatch(path)):
        node = NODE.search(re.sub("%3A|:", "-", at.query, flags=re.I).replace("%3B", ";"))
        node = f"?node-id={node[1]}" if node else ""
        return "figma", fc_core.figma_key(url) + node, m[4], "Figma file", f"https://www.figma.com/{m[1]}/{m[2]}{m[3] or ''}{node}"
    if host == "linear.app" and (m := LINEAR.fullmatch(path)):
        if m[2]:
            return "linear", f"{m[1]}/{m[3]}".upper(), m[4], m[3].upper(), f"https://linear.app/{m[1]}/issue/{m[3].upper()}"
        return "linear", m[8], m[7], f"Linear {m[5]}", f"https://linear.app/{m[1]}/{m[5]}/{m[6]}"
    if host in ("github.com", "www.github.com") and (m := GITHUB.fullmatch(path)):
        return "github", f"{m[1]}/{m[2]}#{m[4]}".lower(), None, f"{m[2]}#{m[4]}", f"https://github.com/{m[1]}/{m[2]}/{m[3]}/{m[4]}"
    if host in ("notion.so", "www.notion.so", "app.notion.com") and (m := NOTION.fullmatch(path)):
        return "doc", m[2], m[1], "Notion page", f"https://{host}{path}"
    if host == "docs.google.com" and (m := GOOGLE.fullmatch(path)):
        return "doc", m[2], None, GOOGLE_NAMES[m[1]], f"https://docs.google.com/{m[1]}/d/{m[2]}"
    return None


def _title(words, name, plain):
    """The words a link was written with, but for an address, which could hold a token; else the name in the address; else the plain one."""
    words = fc_fleetview.one_line((words or "").replace("**", "").replace("`", ""), TITLE_CHARS)
    if words and "://" not in words and (" " in words or "/" not in words):
        return words
    name = fc_fleetview.one_line(re.sub(r"[-_]+", " ", urllib.parse.unquote(name or "")), TITLE_CHARS)
    return name[:1].upper() + name[1:] or plain


def _better(title, other):
    return other if PLAIN.fullmatch(title) else title


def links(text):
    """[(kind, identity, title, url)] of the known links in a text, the same thing once."""
    out = {}
    for m in LINK.finditer(text):
        if not m[2].endswith("...") and (known := _known(m[2].rstrip(".,;:!?_~"))):  # an address cut with dots leads nowhere
            kind, identity, name, plain, url = known
            title, had = _title(m[1], name, plain), out.get((kind, identity))
            out[kind, identity] = (kind, identity, _better(had[2], title), had[3]) if had else (kind, identity, title, url)
    return list(out.values())


def _shown(kind, title, url, main=False, at=None):
    return {"kind": kind, "title": title, "url": url, "main": main, "at": at}


def _titles(view):
    """{(kind, identity): title} of what a project has on record: its synced issues and its stack's PRs."""
    held = [(i["url"], i["title"]) for i in view["issues"].values()] + [(p["github_url"], p["title"]) for p in view["prs"]]
    held.append((view["feature"]["url"], view["feature"]["title"]))
    return {found[:2]: fc_fleetview.one_line(title, TITLE_CHARS) for url, title in held if title for found in links(url)}


def _project(view, titles):
    """The links of one project as `fleet` printed it: the Figma file on record, then those of its tickets in their order."""
    proj = Path(view["worktree"]) / ".compose" / view["project"]
    cache, out = fc_tasks.linear_cache(proj), {}
    def add(text, title=None, main=False):
        for kind, identity, own, url in links(text):
            had = out.get((kind, identity))
            title_now = titles.get((kind, identity)) or title or own
            out[kind, identity] = {**had, "title": _better(had["title"], title_now)} if had else _shown(kind, title_now, url, main)
    file = lambda key, node="": f"https://www.figma.com/design/{key}{node and '?node-id=' + node}"
    if key := fc_framelink.node_file(proj, {})[0]:
        add(file(key), main=True)
    tasks, feature = {t.get("linear"): t for t in cache.get("tasks") or []}, cache.get("feature") or {}
    for ident, issue in [(feature.get("id"), feature), *(cache.get("issues") or {}).items()]:
        task = tasks.get(ident) or {}
        own = fc_framelink.node_file(proj, task)[0]
        for node in task.get("figma_nodes") or [] if own else ():
            add(file(own, node), task.get("title"))
        add(issue.get("description") or "")
    stories = {s["id"] for s in fc_fleetview.stories(cache, view["feature"]["id"], [], "")}
    drawn = [view["feature"]["url"], *(i["url"] for k, i in view["issues"].items() if k in stories), *(p["github_url"] for p in view["prs"])]
    for url in drawn:  # the app shows these from `fleet`
        for found in links(url):
            out.pop(found[:2], None)
    return list(out.values())


def log_of(agent, session):
    """The file of a conversation, by its path or its id; None when there is none, or for a program whose files are not read."""
    if agent not in LOGS:
        return None
    if session.startswith("/") and session.endswith(".jsonl") and os.path.isfile(session):
        return Path(session)
    sid = fc_usage._session_id(session).rsplit("_", 1)[-1]  # a moved file's name may have a time before the id
    if not re.fullmatch(r"[A-Za-z0-9-]+", sid):
        return None
    return max(Path.home().glob(LOGS[agent].format(sid)), key=lambda p: p.stat().st_mtime, default=None)


def _claude(row):
    if row.get("type") == "attachment":  # what the person typed while the manager worked
        queued = row.get("attachment") or {}
        if queued.get("type") != "queued_command" or queued.get("commandMode") != "prompt":
            return ""
        row = {**row, "type": "user", "isMeta": queued.get("isMeta"), "origin": queued.get("origin"), "message": {"content": queued.get("prompt")}}
    message = row.get("message") or {}
    if fc_transcript._main_assistant(row):
        return "" if row.get("isApiErrorMessage") or message.get("model") == "<synthetic>" else fc_transcript._text(message.get("content"))
    return _typed(fc_transcript._text(message.get("content"))) if fc_transcript.is_owner_prompt(row) else ""


def _pi(row):
    message = row.get("message") or {}
    if row.get("type") != "message" or message.get("role") not in ("user", "assistant"):
        return ""
    text = fc_transcript._text(message.get("content"))
    if message["role"] == "assistant":
        return text
    return _typed(text.rpartition("\n</skill>")[2] if text.startswith('<skill name="') else text)  # pi puts the whole skill before what was typed


def _codex(row):
    payload = row.get("payload") or {}
    item = payload.get("item") or {}
    if payload.get("type") != "item_completed" or item.get("type") not in ("UserMessage", "AgentMessage"):
        return ""
    text = "\n".join(b.get("text") or "" for b in item.get("content") or [] if b.get("type") in ("text", "Text"))
    return _typed(text) if item["type"] == "UserMessage" else text


def _typed(text):
    return "" if text.startswith(TYPED_BY_COMPOSE) else REMINDER.sub("", text)


SAID = {"claude": _claude, "pi": _pi, "codex": _codex}  # what the person or the manager wrote in a row, "" for any other row


def folder():
    return Path.home() / ".compose" / "artifacts"


def _kept(path, st):
    """What an earlier read kept of this very file; None when there is nothing, or the file was cut or replaced since."""
    try:
        kept = json.loads(path.read_text())
        found = {(kind, identity): (title, url, int(at)) for kind, identity, title, url, at in kept["links"]}
        return (kept["offset"], found) if kept["inode"] == st.st_ino and 0 < kept["offset"] <= st.st_size else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def conversation(agent, session):
    """[((kind, identity), link)] of one conversation, those used in the last 14 days, the newest first."""
    if not (log := log_of(agent, session)):
        return []
    path, oldest = folder() / fc_sessions._saved_name(log.resolve()), time.time() - UNUSED
    with open(log, "rb") as f:
        st = os.fstat(f.fileno())
        offset, found = _kept(path, st) or (0, {})
        if offset:
            f.seek(offset - 1)
            if f.read(1) != b"\n":  # cut and written anew in place, and longer again
                offset, found = 0, {}
        if not offset and st.st_size > FIRST:
            f.seek(st.st_size - FIRST - 1)
            offset = f.tell() + len(f.readline())
        f.seek(offset)
        for line in f:
            if not line.endswith(b"\n"):  # still being written
                break
            offset += len(line)
            if b"https://" not in line:  # parsing is what a read costs
                continue
            try:
                row = json.loads(line)
                said = SAID[agent](row)
            except (ValueError, AttributeError, TypeError):  # a row of no known shape
                continue
            try:
                at = int(fc_sessions._when(row["timestamp"]).timestamp())
            except (KeyError, ValueError, TypeError):
                at = int(st.st_mtime)
            for kind, identity, title, url in links(said):
                had = found.get((kind, identity))
                found[kind, identity] = (_better(title, had[0]) if had else title, url, at)
    found = {k: v for k, v in found.items() if v[2] > oldest}
    with contextlib.suppress(OSError):  # not kept: the next read begins anew
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.chmod(0o700)
        fc_core.atomic_write(path, json.dumps({"inode": st.st_ino, "offset": offset, "links": [[*k, *v] for k, v in found.items()]}), mode=0o600)
    return [(k, _shown(k[0], title, url, at=at)) for k, (title, url, at) in sorted(found.items(), key=lambda kv: -kv[1][2])]


def _prune():
    """Remove what was kept of conversations nobody asked about for 14 days: every read writes its file."""
    with contextlib.suppress(OSError):
        for p in folder().iterdir():
            if p.stat().st_mtime < time.time() - UNUSED:
                p.unlink()


def _or_empty(read, *args):
    """What `read` gives, [] when it cannot: a damaged project or conversation costs only itself."""
    try:
        return read(*args)
    except Exception:
        return []


def cmd_artifacts(a):
    """Print the links of the folders' projects and of the managers' conversations as JSON."""
    views, _ = fc_fleetview.several(SimpleNamespace(repos=a.repos or ()))
    titles = {}
    for v in views:
        titles.update(_or_empty(_titles, v))
    projects = [{"project": v["project"], "worktree": v["worktree"], "links": _or_empty(_project, v, titles)} for v in views]
    managers = [{"key": key, "links": [{**x, "title": titles.get(k) or x["title"]} for k, x in _or_empty(conversation, agent, session)]}
                for key, agent, session in a.manager or ()]
    _prune()
    print(json.dumps({"projects": projects, "managers": managers}))
