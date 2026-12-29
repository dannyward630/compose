"""What a project's work cost, each dollar once: its history lines, its kept results and its teammates' sessions, and who was paid.
Only what OpenRouter billed is paid; pi and OpenCode put a list price on every other provider's turns too, and those dollars are in no
sum of money, only in `used`, the work: a record that does not say who billed it is counted as such. `compose fleet` prints `bill`, `compose usage` prints `spent`, and
`compose clean` keeps `folder_share` in the history before the folder goes."""
import json, re, time

import fc_config, fc_core, fc_cost, fc_credit, fc_history, fc_limits, fc_tasks

ROLE_KIND = {"lead": "lead", "planner": "plan", "designer": "design", "tests": "test", "builder": "build", "verify": "verify"}
BEGINS = {"fix": "build", "repro": "build", "groundwork": "build", "explore": "plan", "research": "plan", "review": "review",
          **dict.fromkeys(fc_config.PLANNING_ROLES, "plan")}
LINES = {"task": "build", "run-end": "build", "verify-end": "verify"}


def role(record):
    """The app's role for a crew record, whose own is often a family and what it is on: `planner-895`, `design-003`, `tests-1721`."""
    name = str(record.get("role") or "")
    if name == "orchestrator":
        return "lead"
    if name.startswith("planner"):
        return "planner"
    if name.startswith("design"):
        return "designer"
    if name == "verify" or re.match(r"handtest|ht\d", name):  # `handtest-qa`; a team lead names a round's hand testers `ht5-setup`
        return "verify"
    return "tests" if "test" in name else "other"


def kind(record):
    """A crew row's kind of work."""
    name = str(record.get("role") or "")
    return ROLE_KIND.get(role(record)) or next((k for start, k in BEGINS.items() if name.startswith(start)), "other")


def _read(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _billed(split):
    """(dollars, whether that is all) OpenRouter billed, from a record's `providers`; None when a line from before they carried dollars names
    another provider that may have been paid. Jev is reached through OpenRouter; the older `typesafe` rows, on a key of their own, held no dollars."""
    ours = {p: v for p, v in split.items() if p == "jev" or fc_credit.via_openrouter(p)}
    if all("cost" in v for v in split.values()):
        return sum(v["cost"] for v in ours.values()), all(v.get("priced", True) for v in ours.values())
    return None if any(p not in ours and p != "typesafe" and not p.endswith("-subscription") for p in split) else "all"


def _line_paid(proj, e):
    """`_billed` of a run-end or verify-end line; `proj` is None when its folder is gone. A verify line from before it named its
    providers is all OpenRouter's when it passed at once (only judges and reviewers ran, and those pay nobody else), else what the kept
    result of that verify says: a fixer may have run on any model."""
    split = e.get("providers") or {}
    if not e.get("cost"):
        return 0, all(v.get("priced", True) for v in split.values())
    if not split and e["kind"] == "verify-end" and not (e.get("rounds") == 1 and e.get("outcome") == "pass"):
        kept = (_read(proj / "results" / f"{n}.json", {}).get("cost") or {} for n in ("verify", "smoke", "review") if proj)
        if not (split := next((fc_history.providers(c) for c in kept if c.get("total") == e["cost"]), {})):
            return None
    got = _billed(split) if split else "all"
    return (e["cost"], True) if got == "all" else got


def _task_paid(proj, row, model):
    """The dollars of a task's kept result that OpenRouter billed; None when nothing says what ran it. pi and OpenCode put a list price on
    every provider's turns, a subscription's too, so the model's id decides (fc_credit.via_openrouter), turn by turn when a fallback
    changed who bills. `model` is the history's: a task finished by hand no longer names its own."""
    result = _read(proj / "results" / f"{row['id']}.json", {})
    log = result.get("log") or []
    if switches := [e["fallback"] for e in log if e.get("fallback")]:
        chain = [switches[0]["from"], *(s["to"] for s in switches)]
    else:
        own = result.get("model")
        chain = [model if own in (None, "orchestrator") else own]
    if None in chain:
        return None
    if len({fc_credit.via_openrouter(m) for m in chain}) == 1:  # the log misses a turn that gave up on rate limits
        return row["cost"] if fc_credit.via_openrouter(chain[0]) else 0
    ran, total = chain[0], 0
    for e in log:
        if fc_credit.via_openrouter(ran):
            total += (e.get("usage") or {}).get("cost") or 0
        ran = (e.get("fallback") or {}).get("to", ran)
    return total


def _spans(past):
    """[(from, to, run-end line)] of the runs that ended with their whole bill. A run's start line is the last one no later than its end
    less the seconds it took, so a run that died, or one beside it, is not taken for its start."""
    starts, out = [e["at"] for e in past if e.get("kind") == "run-start"], []
    for e in past:
        if e.get("kind") == "run-end" and "cost" in e and e["at"]:
            latest, lost = (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(fc_core.report_time(e["at"]) - (e.get("seconds") or 0) + d)) for d in (2, -2))
            out.append((max((s for s in starts if s <= latest), default=lost), e["at"], e))  # with its start line lost, its first task is still inside
    return out


def _parts(proj, rows, past):
    """Every dollar of the history lines `past` and the kept results `rows` once, as (its line or None, kind of line, paid, whole, (cost, list)).
    `paid` is what OpenRouter billed, None when nothing says who did; `whole` whether that is all; cost and list are what the record says,
    whoever was paid. A run's end line holds its tasks, its own calls and its judges: its tasks take their share of it and the end keeps
    the rest, so a run adds up to its bill. A run that cannot be told apart is counted by its tasks. Of a task's newest go the kept result
    tells more than its line; a result no line holds is a part of its own, unless the run it began in does."""
    runs = [{"from": a, "to": b, "end": e, "bill": _line_paid(proj, e), "left": (e["cost"] or 0, e.get("reference_cost") or 0)} for a, b, e in _spans(past)]
    unpaid = [r["bill"] and r["bill"][0] for r in runs]  # what is left of each run's bill
    def run(at, known=(True, False)):
        return next((i for k in known for i, r in enumerate(runs) if (r["bill"] is not None) == k and at and r["from"] <= at <= r["to"]), None)
    def share(i, spent):
        if i is not None:
            runs[i]["left"] = tuple(x - y for x, y in zip(runs[i]["left"], spent))
    tasks = [e for e in past if e.get("kind") == "task"]
    newest = {e.get("task"): e for e in tasks}
    said = {}
    for r in rows:
        spent, began, line = (r.get("cost") or 0, r.get("reference_cost") or 0), r.get("started_at"), newest.get(r["id"], {})
        at = began or line.get("at")
        if not any(spent) or run(at, (True,)) is not None:
            continue
        got = _task_paid(proj, r, line.get("model")) if spent[0] else 0
        if line and (not began or began <= line["at"]):
            said[r["id"]] = got  # its history line is the same go
        else:
            share(run(at), spent)
            yield None, "task", got, True, spent
    for e in tasks:
        spent, i = (e.get("cost") or 0, e.get("reference_cost") or 0), run(e["at"])
        if e is newest[e.get("task")] and e.get("task") in said:
            got = said[e.get("task")]
        else:
            got = 0 if not spent[0] else None if not e.get("model") else spent[0] if fc_credit.via_openrouter(e["model"]) else 0
        share(i, spent)
        if i is not None and unpaid[i] is not None:
            got = min(got or 0, unpaid[i])
            unpaid[i] -= got
        yield e, "task", got, True, spent
    for e in past:
        if e.get("kind") == "verify-end":
            got, whole = _line_paid(proj, e) or (None, False)
            yield e, "verify-end", got, whole, (e.get("cost") or 0, e.get("reference_cost") or 0)
    for r, got in zip(runs, unpaid):
        yield r["end"], "run-end", got, bool(r["bill"] and r["bill"][1]), tuple(max(0.0, x) for x in r["left"])


def bill(proj, rows, past):
    """(dollars, whether that is all) OpenRouter billed for the project's runs and verifies, each once. `rows` are the board's."""
    found = [(got, whole) for _, _, got, whole, _ in _parts(proj, rows, past)]
    return sum(got or 0 for got, _ in found), all(got is not None and whole for got, whole in found)


def session(row):
    """fc_cost.priced of a teammate's row, None also for dollars that OpenRouter did not bill: a session's log names the model, not who was paid."""
    p = fc_cost.priced(row)
    return None if p and p[0] and not fc_credit.via_openrouter(row["model"]) else p


def _add(spend, kind, *sums):
    spend["kinds"][kind] = [a + b for a, b in zip(spend["kinds"].get(kind, [0.0] * len(sums)), sums)]


def _merge(spent, more, sign=1):
    for part, spend in more.items():
        spent[part]["uncounted"] += sign * spend["uncounted"]
        for k, sums in spend["kinds"].items():
            _add(spent[part], k, *(sign * x for x in sums))


def _numbers(record):
    """A record with its dollars as numbers and its time as text, so a bad one costs only itself."""
    return {**record, "at": record["at"] if isinstance(record.get("at"), str) else "",
            **{k: fc_limits.number(record[k]) or 0 for k in ("cost", "reference_cost") if k in record}}


def spent(proj, lines, day):
    """{"today", "total", "used"} of one project from its history lines and, while its folder `proj` stands (else None), its result files
    and teammates: each {"kinds": {kind: sums}, "uncounted": n}, the sums [paid, list], and for `used` the day's [tokens weighed by price]."""
    out = {part: {"kinds": {}, "uncounted": 0} for part in ("today", "total", "used")}
    lines, results = [_numbers(e) for e in lines], []
    for task in (fc_tasks.linear_cache(proj).get("tasks") or []) if proj else []:
        result = _read(proj / "results" / f"{task['id']}.json", None)
        if isinstance(result, dict):
            results.append({**_numbers(result), "id": str(task["id"])})
    for e, what, got, whole, (cost, listed) in _parts(proj, results, lines):
        now = e is not None and e["at"][:10] == day  # a result file names no day it was paid
        for part in ("total", "today") if now else ("total",):
            _add(out[part], LINES[what], got or 0, listed)
            out[part]["uncounted"] += got is None or not whole
        if now:
            _add(out["used"], LINES[what], (cost + listed) / fc_cost.UNIT)  # a history line holds dollars and no split of tokens
    for e in lines:
        if e.get("kind") == "clean":  # what a folder of this name held (folder_share)
            _merge(out, {part: spend for part, spend in e["folder"].items() if part == "total" or e["at"][:10] == day})
    cleaned = max((fc_core.report_time(e["at"]) for e in lines if e.get("kind") == "clean" and e["at"]), default=0)  # its line holds every session before it
    for row in fc_cost.rows(proj, day=day, since=cleaned) if proj else []:
        if row["role"] == "run":  # a run provider: its dollars are in the task lines
            continue
        began = row["started_at"][:10] == day
        if row["used"] is not None:
            _add(out["used"], kind(row), row["used"])
        if row["used"] is None and row["logged"] or began and row["input"] is None:  # a log that cannot be counted, or none of today's own
            out["used"]["uncounted"] += 1
        for part, tokens in (("total", row), ("today", row["day"])):
            seen = {**row, **tokens} if tokens and tokens["input"] is not None else None
            if seen and (dollars := session(seen)):
                _add(out[part], kind(row), *dollars)
            elif part == "total" or began or seen and fc_cost.priced(seen):  # the last: dollars of the day that nobody is known to have been paid
                out[part]["uncounted"] += 1
    return out


def folder_share(proj, repo):
    """What `spent` counts from the project's folder that its history lines alone do not give, for the `clean` line that outlives the
    folder; None when it cannot be read: a clean never fails for its figures."""
    try:
        lines, day = fc_history.read(repo, proj.name, 0), time.strftime("%Y-%m-%d")
        share = spent(proj, lines, day)
        _merge(share, spent(None, lines, day), -1)
        return share
    except (Exception, SystemExit):
        return None
