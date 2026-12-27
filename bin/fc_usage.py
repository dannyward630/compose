"""`compose usage`: what each subscription has left, and what the work cost, today and in all, by piece of work and by kind of
work. It covers the active workspace and needs no repository. Dollars paid (`real`) and the list price of what a subscription
covered (`list`) are never added together: only the order of the pieces looks at both. `used` is the work in tokens weighed by
their price (fc_cost.UNIT), for each piece today and, with --manager, for a manager's own conversation."""
import argparse, contextlib, json, re, sys, threading, time
from pathlib import Path

import fc_appview, fc_config, fc_core, fc_cost, fc_history, fc_limits, fc_repos, fc_tasks

KINDS = ("lead", "plan", "design", "test", "build", "review", "verify", "other")  # in the order printed
ROLE_KIND = {"lead": "lead", "planner": "plan", "designer": "design", "tests": "test", "builder": "build", "verify": "verify"}
BEGINS = {"fix": "build", "repro": "build", "groundwork": "build", "explore": "plan", "research": "plan", "review": "review",
          **dict.fromkeys(fc_config.PLANNING_ROLES, "plan")}
LINES = {"task": "build", "verify-end": "verify"}  # a run-end holds its tasks' dollars again: see _run_extra


def kind(record):
    """A crew row's kind of work."""
    role = str(record.get("role") or "")
    return ROLE_KIND.get(fc_appview._role(record)) or next((k for start, k in BEGINS.items() if role.startswith(start)), "other")


def _add(spend, kind, real, listed):
    sums = spend["kinds"].setdefault(kind, [0.0, 0.0])
    sums[0] += real
    sums[1] += listed


def _number(x):
    return fc_limits.number(x) or 0


def _dollars(line):
    return _number(line.get("cost")), _number(line.get("reference_cost"))


def _run_extra(lines):
    """(run-end line, (real, list)) of what each run cost beyond its tasks: its end holds the whole run's ledger, with the run's own
    model calls that no task line has. An end with no start before it, or with no cost (an interrupted run), adds nothing."""
    tasks = None  # the dollars of the task lines since the run began
    for e in lines:
        if e.get("kind") == "run-start":
            tasks = [0.0, 0.0]
        elif tasks and e.get("kind") == "task":
            tasks = [a + b for a, b in zip(tasks, _dollars(e))]
        elif tasks and e.get("kind") == "run-end":
            yield e, [max(0.0, a - b) for a, b in zip(_dollars(e), tasks)]
            tasks = None


def _printed(spend):
    """The contract's `today` or `total`: the sums are taken from the rounded kinds, so the kinds add up to them as printed."""
    kinds = [{"kind": k, "real": round(spend["kinds"][k][0], 4), "list": round(spend["kinds"][k][1], 4)} for k in KINDS if k in spend["kinds"]]
    kinds = [k for k in kinds if k["real"] or k["list"]]
    return {**{d: round(sum((k[d] for k in kinds), 0.0), 4) for d in ("real", "list")}, "uncounted": spend["uncounted"], "kinds": kinds}


def _used(used):
    """The contract's `used`: whole numbers, `today` the sum of the printed kinds."""
    kinds = [{"kind": k, "used": round(used["kinds"].get(k, 0))} for k in KINDS]
    kinds = [k for k in kinds if k["used"] > 0]
    return {"today": sum(k["used"] for k in kinds), "uncounted": used["uncounted"], "kinds": kinds}


def _piece(slug, proj, lines, day):
    """(title, today, total, used) of one project from its history lines and, while its folder stands, its result files and teammates."""
    today, total, used = ({"kinds": {}, "uncounted": 0} for _ in range(3))
    def add_used(kind, tokens):
        used["kinds"][kind] = used["kinds"].get(kind, 0) + tokens
    spent = [(e, LINES[str(e.get("kind"))], _dollars(e)) for e in lines if str(e.get("kind")) in LINES]
    for e, k, dollars in spent + [(e, "build", extra) for e, extra in _run_extra(lines)]:
        for spend in (total, today) if str(e.get("at"))[:10] == day else (total,):
            _add(spend, k, *dollars)
        if str(e.get("at"))[:10] == day:
            add_used(k, sum(dollars) / fc_cost.UNIT)  # a history line holds dollars and no split of tokens
    if not proj:
        return slug, _printed(today), _printed(total), _used(used)
    cache = fc_tasks.linear_cache(proj)
    recorded = {str(e.get("task")) for e in lines if e.get("kind") == "task"}
    for task in cache.get("tasks") or []:
        if str(task["id"]) in recorded:
            continue
        try:
            result = json.loads((proj / "results" / f"{task['id']}.json").read_text())
        except (OSError, ValueError):
            continue
        if isinstance(result, dict):
            _add(total, "build", *_dollars(result))  # the file names no day it was paid
    for row in fc_cost.rows(proj, day=day):
        if row["role"] == "run":  # a run provider: its dollars are in the task lines
            continue
        began = row["started_at"][:10] == day
        if row["used"] is not None:
            add_used(kind(row), row["used"])
        if row["used"] is None and row["logged"] or began and row["input"] is None:  # a log that cannot be counted, or none of today's own
            used["uncounted"] += 1
        for spend, tokens in ((total, row), (today, row["day"])):
            dollars = None if not tokens or tokens["input"] is None else fc_cost.priced({**row, **tokens})
            if dollars:
                _add(spend, kind(row), *dollars)
            elif spend is total or began:
                spend["uncounted"] += 1
    return (cache.get("feature") or {}).get("title") or slug, _printed(today), _printed(total), _used(used)


def _left_out(what):
    """Say that money is missing from the figures. The error's text is not quoted."""
    print(f"compose usage: {what} could not be read and is not counted", file=sys.stderr)


def work(repo, name, day):
    """The contract's `work` entries of one repo, unsorted: every project with a cost or an uncounted teammate, or with something used
    or uncounted today, one whose folder is gone included. `name` stands for the repo when it cannot say its own. A project that cannot be read is left out."""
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
        _left_out(slug)
    out = []
    for slug in sorted({*projects, *lines} - {*damaged}):
        worktree, proj = projects.get(slug, (None, None))
        try:
            title, today, total, used = _piece(slug, proj, lines.get(slug, []), day)
        except Exception:  # whatever one damaged project raises, the rest are printed
            _left_out(slug)
            continue
        if total["kinds"] or total["uncounted"] or used["today"] or used["uncounted"]:
            out.append({"project": slug, "worktree": worktree and str(worktree), "repo": name, "title": title, "today": today, "total": total, "used": used})
    return out


def _checkout_of(folder):
    """The main checkout of the repository a folder is in, None for a folder in none."""
    c = fc_core.checkout(folder)
    return c and str(c.main)


def _workspace_work(day, folders=()):
    """The work of every repo of the active workspace and of the folders' repositories, today's largest first, then the largest in all. A repo that cannot be read is left out."""
    out, seen = [], set()
    for name, path in [*sorted(fc_repos.paths().items()), *((None, f) for f in folders)]:  # a folder has no recorded name
        try:
            main = fc_history.main_repo(path) if name else _checkout_of(path)
            if main and main not in seen:
                seen.add(main)
                out += work(main, name or Path(main).name, day)
        except Exception:
            _left_out(name or Path(path).name)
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


def _manager_used(agent, session, day):
    """What one conversation used on the day; None when it cannot be counted. `session` is an id or a log's path, of which only
    the file's name is used: the log is looked up under Claude Code's own folder, by an id that is safe in a file name."""
    sid = session.rsplit("/", 1)[-1]
    sid = sid[:-len(".jsonl")] if sid.endswith(".jsonl") else sid
    if agent != "claude" or not re.fullmatch(r"[A-Za-z0-9_-]+", sid):
        return None
    try:
        log = max((Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl"), key=lambda p: p.stat().st_mtime, default=None)
    except OSError:
        return None
    return log and fc_cost.countable(log, day)


def cmd_usage(a):
    """Print the subscriptions and the work. The limits are asked while the spend is added up, as one after the other could pass
    the 20 seconds the app waits; when either fails, the other is still printed."""
    day, answered = time.strftime("%Y-%m-%d"), []
    def ask():
        with contextlib.suppress(Exception):  # no error is quoted: it could name the account
            answered.append(fc_limits.read())
    asking = threading.Thread(target=ask, daemon=True)  # daemon: a Ctrl-C is not held up, and compose then ends the programs
    asking.start()
    try:
        found = _workspace_work(day, a.repos or ())
    except Exception:
        found = None
        _left_out("the spend")
    managers = [{"key": key, "used": _manager_used(agent, session, day)} for key, agent, session in (a.manager or ()) if a.json]
    asking.join()
    limits = answered[0] if answered else {"subscriptions": [], "openrouter": None}
    if a.json:
        print(json.dumps({"day": day, "subscriptions": limits["subscriptions"], **({"managers": managers} if managers else {}),
                          "account": {"workspace": fc_config.WORKSPACE, "openrouter": limits["openrouter"]}, "work": found or []}))
        return
    for sub in limits["subscriptions"]:
        print(_line(sub))
    if found is not None:
        paid, covered = (sum(w["today"][d] for w in found) for d in ("real", "list"))
        print(f"today  paid ${paid:.2f}  covered ${covered:.2f}")
