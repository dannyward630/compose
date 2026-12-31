"""`compose usage`: what each subscription has left, and what the work cost, today and in all, by piece of work and by kind of
work. It covers the active workspace and needs no repository. Dollars paid (`real`, what OpenRouter billed and nothing else) and the list price of what a subscription
covered (`list`) are never added together: only the order of the pieces looks at both. `used` is the work in tokens weighed by
their price (fc_cost.UNIT), for each piece today and, with --manager, for a manager's own conversation."""
import argparse, contextlib, json, re, sys, threading, time
from pathlib import Path

import fc_config, fc_core, fc_cost, fc_herdr, fc_history, fc_limits, fc_repos, fc_spend, fc_tasks

KINDS = ("lead", "plan", "design", "test", "build", "review", "verify", "other")  # in the order printed

def _printed(spend):
    """The contract's `today` or `total`: the sums are taken from the rounded kinds, so the kinds add up to them as printed."""
    kinds = [{"kind": k, "real": round(spend["kinds"][k][0], 4), "list": round(spend["kinds"][k][1], 4)} for k in KINDS if k in spend["kinds"]]
    kinds = [k for k in kinds if k["real"] or k["list"]]
    return {**{d: round(sum((k[d] for k in kinds), 0.0), 4) for d in ("real", "list")}, "uncounted": spend["uncounted"], "kinds": kinds}


def _used(used):
    """The contract's `used`: whole numbers, `today` the sum of the printed kinds."""
    kinds = [{"kind": k, "used": round(used["kinds"].get(k, [0])[0])} for k in KINDS]
    kinds = [k for k in kinds if k["used"] > 0]
    return {"today": sum(k["used"] for k in kinds), "uncounted": used["uncounted"], "kinds": kinds}


def _piece(slug, proj, lines, day):
    """(title, today, total, used) of one project from its history lines and, while its folder stands, its result files and teammates."""
    spent = fc_spend.spent(proj, lines, day)
    title = ((fc_tasks.linear_cache(proj) if proj else {}).get("feature") or {}).get("title")
    return title or slug, _printed(spent["today"]), _printed(spent["total"]), _used(spent["used"])


def _left_out(left, what, asked=None, project=None, repo=None):
    """Say that money is missing from the figures, on stderr and in `left`, the contract's `left_out`: `fleet`'s entry with the repo's name
    beside it. The error's text is not quoted."""
    why = "could not be read and is not counted"
    print(f"compose usage: {what} {why}", file=sys.stderr)
    left.append({"asked": asked, "project": project, "repo": repo, "why": why})


def work(repo, name, day, left, asked=None):
    """The contract's `work` entries of one repo, unsorted: every project with a cost or an uncounted teammate, or with something used
    or uncounted today, one whose folder is gone included. `name` stands for the repo when it cannot say its own. A project that cannot be read is
    noted in `left`, under `asked`, the folder that led here."""
    repo, lines, projects, damaged = Path(repo), {}, {}, {}
    for e in fc_history.read(repo, None, 0):
        if isinstance(e.get("project"), str):
            lines.setdefault(e["project"], []).append(e)
    if repo.is_dir():
        projects = fc_core.all_projects(repo, damaged)
        try:
            name = fc_repos.repo_name(repo) or name  # as `fleet` names it
        except (OSError, ValueError):
            pass
    for slug in damaged:  # and not listed from its history, as a project whose folder is gone would be
        _left_out(left, slug, asked, slug, name)
    out = []
    for slug in sorted({*projects, *lines} - {*damaged}):
        worktree, proj = projects.get(slug, (None, None))
        try:
            title, today, total, used = _piece(slug, proj, lines.get(slug, []), day)
        except Exception:  # whatever one damaged project raises, the rest are printed
            _left_out(left, slug, asked, slug, name)
            continue
        if total["kinds"] or total["uncounted"] or used["today"] or used["uncounted"]:
            last = (lines.get(slug) or [{}])[-1]
            gone = not proj and last.get("kind") != "clean"  # no line says what its folder held
            drove = fc_herdr.driver(proj) if proj else None if gone else last.get("manager")
            out.append({"project": slug, "worktree": worktree and str(worktree), "repo": name, "title": title, "manager": drove, "today": today, "total": total, "used": used, "partial": gone})
    return out


def _checkout_of(folder):
    """The main checkout of the repository a folder is in, None for a folder in none."""
    c = fc_core.checkout(folder)
    return c and str(c.main)


def _workspace_work(day, left, folders=()):
    """The work of every repo of the active workspace and of the folders' repositories, today's largest first, then the largest in all. A repo that cannot be read is noted in `left`."""
    out, seen = [], set()
    for name, path in [*sorted(fc_repos.paths().items()), *((None, f) for f in folders)]:  # a folder has no recorded name
        try:
            main = fc_history.main_repo(path) if name else _checkout_of(path)
            if main and main not in seen:
                seen.add(main)
                out += work(main, name or Path(main).name, day, left, path)
        except Exception:
            _left_out(left, name or Path(path).name, path, None, name or Path(path).name)
    size = lambda spend: spend["real"] + spend["list"]  # an order, as the app's bars measure a piece; never printed
    return sorted(out, key=lambda w: (-size(w["today"]), -size(w["total"]), w["repo"], w["project"]))


def _span(minutes):
    if not minutes:
        return "window"
    return next((f"{minutes // n:g}{unit}" for n, unit in ((1440, "d"), (60, "h")) if not minutes % n), f"{minutes:g}m")


def _line(sub):
    """`claude max  5h 59% used, 7d Opus 34% used`."""
    windows = ", ".join(" ".join(filter(None, (_span(w["minutes"]), w["only"], "unknown" if w["used"] is None else f"{w['used']:g}% used")))
                        for w in sub["windows"])
    return f"{sub['program']} {sub['plan'] or ''}".rstrip() + f"  {windows}" + ("" if sub["as_of"] is None else "  (last known)")


def manager(text):
    """A --manager argument as (key, agent, session). The key may hold colons, so it ends at the first "="."""
    key, equals, rest = text.partition("=")
    agent, colon, session = rest.partition(":")
    if not (equals and colon):
        raise argparse.ArgumentTypeError("expected KEY=AGENT:SESSION")  # the text holds a session id: not quoted
    return key, agent, session


def _session_id(session):
    """The id of a conversation given as one, or as its log's path."""
    return session.rsplit("/", 1)[-1].removesuffix(".jsonl")


def _name_drivers(found, asked):
    """Add to each piece's `manager` the `key` of the --manager argument that names its conversation. The pane is not looked at: its
    number is given out again."""
    keys = {(agent, _session_id(session)): key for key, agent, session in asked}
    for piece in found:
        held = (piece["manager"] or {}).get("conversation")
        if isinstance(held, dict) and (key := keys.get((held.get("agent"), _session_id(str(held.get("value")))))) is not None:
            piece["manager"] = {**piece["manager"], "key": key}


def _manager_used(agent, session, day):
    """What one conversation used on the day; None when it cannot be counted. `session` is an id or a log's path, of which only
    the file's name is used: the log is looked up under Claude Code's own folder, by an id that is safe in a file name."""
    sid = _session_id(session)
    if agent != "claude" or not re.fullmatch(r"[A-Za-z0-9_-]+", sid):
        return None
    try:
        log = max((Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl"), key=lambda p: p.stat().st_mtime, default=None)
    except OSError:
        return None
    return log and fc_cost.countable(log, day)


def cmd_usage(a):
    """Print the subscriptions and the work. The limits are asked while the spend is added up, as one after the other could pass
    the 20 seconds the app waits; when either fails, the other is still printed. It exits 1 when the spend
    as a whole could not be read, after it printed what it has."""
    day, answered, left = time.strftime("%Y-%m-%d"), [], []
    def ask():
        with contextlib.suppress(Exception):  # no error is quoted: it could name the account
            answered.append(fc_limits.read())
    asking = threading.Thread(target=ask, daemon=True)  # daemon: a Ctrl-C is not held up, and compose then ends the programs
    asking.start()
    try:
        found = _workspace_work(day, left, a.repos or ())
    except Exception:
        found = None
        _left_out(left, "the spend")
    managers = [{"key": key, "used": _manager_used(agent, session, day)} for key, agent, session in (a.manager or ()) if a.json]
    _name_drivers(found or [], a.manager or ())
    asking.join()
    limits = answered[0] if answered else {"subscriptions": [], "openrouter": None}
    if a.json:
        print(json.dumps({"day": day, "subscriptions": limits["subscriptions"], **({"managers": managers} if managers else {}),
                          "account": {"workspace": fc_config.WORKSPACE, "openrouter": limits["openrouter"]}, "work": found or [], "left_out": left}))
    for sub in () if a.json else limits["subscriptions"]:
        print(_line(sub))
    if found is None:
        sys.exit(1)  # not 2, on which the app asks again as it would an older compose
    if not a.json:
        paid, covered = (sum(w["today"][d] for w in found) for d in ("real", "list"))
        print(f"today  paid ${paid:.2f}  covered ${covered:.2f}")
