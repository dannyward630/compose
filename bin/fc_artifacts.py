"""`compose artifacts`: the links a person may want beside a manager's work, for a host's panel: the Figma file on record, and the Figma,
Linear, GitHub and document links in a project's synced tickets and in what a manager and its person wrote to each other.

No link is opened and no model asked; only --live asks Linear and GitHub, how the tickets and PRs are now. The PRs, the stories and the feature are left to `fleet`. A conversation can be hundreds of
megabytes, so what was found and how far was read is kept in ~/.compose/artifacts, one private file for each, and only new lines are read."""
import concurrent.futures, contextlib, itertools, json, os, re, time, urllib.parse
from pathlib import Path
from types import SimpleNamespace

import fc_auth, fc_config, fc_core, fc_fleetview, fc_framelink, fc_linearapi, fc_linearwait, fc_repos, fc_sessions, fc_signlinear, fc_tasks, fc_transcript, fc_usage

FIRST = 200 << 20  # bytes of a conversation's end that the first read takes
UNUSED = 14 * 86400  # seconds after which a link, or a file of what was read, goes
TITLE_CHARS = 200
SECONDS = 5  # the most that --live waits for Linear and for GitHub, which are asked at the same time
SIGNED_IN_BATCH = 10  # fc_lineardoor.BATCH, of a module that only a sign-in loads
TICKETS = """query($filter: IssueFilter, $after: String) { issues(first: 250, after: $after, filter: $filter) {
  nodes { identifier title url state { name type } parent { identifier } labels(first: 20) { nodes { name } } } pageInfo { hasNextPage endCursor } } }"""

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


def _drawn(view):
    """The identities of a project's feature, first, and of its stories, which the app draws from `fleet` or from `tickets`."""
    cache, feature = fc_tasks.linear_cache(Path(view["worktree"]) / ".compose" / view["project"]), view["feature"]
    urls = [feature["url"], *(view["issues"][s["id"]]["url"] for s in fc_fleetview.stories(cache, feature["id"], [], "") if s["id"] != feature["id"])]
    return [identity for url in urls for _, identity, _, _ in links(url)]


def _project(view, titles):
    """[((kind, identity), link)] of one project as `fleet` printed it: the Figma file on record, then those of its tickets in their order, without the stack's own PRs."""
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
    shown = {found[:2] for p in view["prs"] for found in links(p["github_url"])}
    return [(k, x) for k, x in out.items() if k not in shown]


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


def _together(fn, things):
    """[fn(thing)] of all things at the same time; it raises when one has no answer after SECONDS."""
    with concurrent.futures.ThreadPoolExecutor(max(1, len(things))) as pool:
        return list(pool.map(lambda thing: fc_linearwait.within(SECONDS, lambda: fn(thing)), things))


def _workspace_of(view, held):
    """The workspace a project's repo is recorded under, the active one before another and when there is none."""
    names = [w for w, repos in held.items() if any(fc_repos.same(name, view["repo"]) for name in repos)]
    return fc_config.WORKSPACE if fc_config.WORKSPACE in names or not names else names[0]


def _rows(filter, key, states):
    """Every issue that passes the filter."""
    out, after = [], None
    while True:
        page = fc_linearapi.linear_gql(TICKETS, {"filter": filter, "after": after}, key, states)["issues"]
        out += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return out
        after = page["pageInfo"]["endCursor"]


def _linear(workspace, wanted, features):
    """({identity: ticket} of the wanted issues and the children of the features as Linear has them now, why there is none), the reason named as
    fc_fleetview.gh_answer does. It asks with the workspace's own key or sign-in, and only reads: one question with a key; a browser sign-in's
    tool takes few tickets at once, so then several at the same time."""
    ids, parents, now = (*(sorted({i.partition("/")[2] for i in some}) for some in (wanted, features)), {})
    if not ids:
        return {}, ""
    try:
        if not (key := fc_signlinear.token(fc_auth.read_auth(fc_config.AUTH_PATH), workspace)):
            return {}, "signed_out" if fc_signlinear.ended(fc_config.AUTH_PATH, workspace) else "missing_key"
        states = fc_config.settings({**fc_config.read_config(), "workspace": workspace})[1].get("linear_states") or {}
        by_id, by_parent = (lambda some: {"id": {"in": some}}), (lambda some: {"parent": {"id": {"in": some}}})
        if key in fc_signlinear.TOKENS:
            asked = [by(some[at:at + SIGNED_IN_BATCH]) for by, some in ((by_id, ids), (by_parent, parents)) for at in range(0, len(some), SIGNED_IN_BATCH)]
        else:
            asked = [{"or": [by_id(ids), by_parent(parents)]} if parents else by_id(ids)]
        for row in itertools.chain(*_together(lambda filter: _rows(filter, key, states), asked)):
            [(_, identity, _, url)] = links(row["url"])
            now[identity] = {"id": row["identifier"], "title": fc_fleetview.one_line(row["title"], TITLE_CHARS) or row["identifier"], "status": fc_tasks.state_name(row["state"]), "url": url,
                             "done": row["state"]["type"] in ("completed", "canceled", "duplicate"), "parent": (row["parent"] or {}).get("identifier"), "story": any(l["name"] == "Story" for l in row["labels"]["nodes"])}
    except (fc_signlinear.SignInNeeded, fc_signlinear.TurnedAway):
        return {}, "signed_out"
    except (Exception, SystemExit) as e:  # the error is not quoted; an exit is a setting that cannot be read
        return {}, "signed_out" if getattr(e, "code", None) == 401 else "no_answer"
    return now, ""


def _stories(view, feature, now):
    """The identities of the project's stories as Linear has them: the feature's children that fleet would tell for stories, and the
    synced stories of another parent that are still under it. A project that names its stories in linear.json gets no others."""
    proj = Path(view["worktree"]) / ".compose" / view["project"]
    cache, org, top = fc_tasks.linear_cache(proj), *feature.split("/")
    issues = cache.get("issues") or {}
    held = {(issues.get(t.get("linear")) or {}).get("parentId") for t in cache.get("tasks") or []}  # what has tasks of its own
    known = {s["id"]: issues[s["id"]].get("parentId") for s in fc_fleetview.stories(cache, top, [], "")}
    named = json.loads((proj / "linear.json").read_text()).get("stories") or ()
    out = []
    for identity, t in now.items():
        ours = t["parent"] == top and (not named or t["id"] in named) or t["id"] in known and known[t["id"]] == t["parent"]
        if identity.startswith(org + "/") and identity != feature and ours and (t["story"] or t["parent"] == top and t["id"] in held):
            out.append(identity)
    return sorted(out, key=lambda identity: int(identity.rpartition("-")[2]))


def _over(views, urls):
    """The identities of the PRs among `urls`, in the views' own repos, that GitHub says are merged or closed."""
    repos, asked = {v["repo"].lower(): v["repo"] for v in views if v["repo"]}, {}
    for url in dict.fromkeys(urls):
        m = GITHUB.fullmatch(urllib.parse.urlsplit(url).path)
        if m and m[3] == "pull" and (repo := repos.get(f"{m[1]}/{m[2]}".lower())):
            asked.setdefault(repo, []).append(int(m[4]))
    answers = _together(lambda repo: fc_fleetview.gh_answer(repo, asked[repo])[0], list(asked))
    return {f"{repo}#{n}".lower() for repo, known in zip(asked, answers) for n, pr in known.items() if pr["state"] in ("merged", "closed")}


def cmd_artifacts(a):
    """Print the links of the folders' projects and of the managers' conversations as JSON. With --live, Linear is asked how the tickets are
    now, each workspace for its own repos, and GitHub which PRs are over, all at once; nothing of it is written anywhere."""
    views, _ = fc_fleetview.several(SimpleNamespace(repos=a.repos or ()))
    titles, now, over, out, silent = {}, {}, set(), {}, {}
    for v in views:
        titles.update(_or_empty(_titles, v))
    projects = [(v, _or_empty(_project, v, titles), _or_empty(_drawn, v)) for v in views]
    managers = [(key, _or_empty(conversation, agent, session)) for key, agent, session in a.manager or ()]
    _prune()
    issue = lambda k, x: k[0] == "linear" and "/issue/" in x["url"]
    orgs, held = {}, fc_repos.read_all()
    for v, _, drawn in projects:
        if drawn:
            orgs.setdefault(drawn[0].partition("/")[0], _workspace_of(v, held))
    workspace = lambda identity: orgs.get(identity.partition("/")[0], fc_config.WORKSPACE)  # that of the projects of the same organization in Linear
    if a.live:
        found = [x for _, linked, *_ in (*projects, *managers) for x in linked]
        wanted, features = {}, {drawn[0] for _, _, drawn in projects if drawn}
        for identity in {i for _, _, drawn in projects for i in drawn} | {k[1] for k, x in found if issue(k, x)}:
            wanted.setdefault(workspace(identity), set()).add(identity)
        with concurrent.futures.ThreadPoolExecutor(len(wanted) + 1) as pool:
            github = pool.submit(_or_empty, _over, views, [x["url"] for k, x in found if k[0] == "github"])
            answers = {w: pool.submit(_linear, w, ids, ids & features) for w, ids in wanted.items()}
        over = set(github.result())
        for w, answer in answers.items():
            got, silent[w] = answer.result()
            now.update(got)
    def current(linked, shown=()):
        """The links but for what is shown elsewhere, with what is known now; what is done goes to the end."""
        out = []
        for k, x in linked:
            if k[0] == "linear" and k[1] in shown:
                continue
            x, ticket = {**x, "title": titles.get(k) or x["title"]}, now.get(k[1]) if issue(k, x) else None
            if ticket:
                x.update(title=ticket["title"], status=ticket["status"])
            elif issue(k, x) and silent.get(workspace(k[1])) == "":  # archived, gone, or another organization's
                x["status"] = None
            if ticket and ticket["done"] or k[0] == "github" and k[1] in over:
                x["done"] = True
            out.append(x)
        return sorted(out, key=lambda x: "done" in x)
    def project(v, linked, drawn):
        out = {"project": v["project"], "worktree": v["worktree"]}
        if a.live:
            out["linear"] = (silent[workspace(drawn[0])] or ("" if drawn[0] in now else "no_answer")) if drawn else ""  # "" too with nothing to ask
        if drawn and drawn[0] in now:
            drawn = [drawn[0], *_or_empty(_stories, v, drawn[0], now)]
            out["tickets"] = [{**{k: now[i][k] for k in ("id", "title", "status", "url")}, "feature": i == drawn[0]} for i in drawn]
        return {**out, "links": current(linked, drawn)}
    printed = [project(*p) for p in projects]
    if a.live:
        out = {"linear": next(filter(None, [p["linear"] for p in printed] or silent.values()), ""), "read_at": int(time.time())}
    print(json.dumps({"projects": printed, "managers": [{"key": key, "links": current(linked)} for key, linked in managers], **out}))
