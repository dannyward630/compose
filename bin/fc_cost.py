import json, re
from pathlib import Path

import fc_config, fc_core, fc_sessions

FIELDS = ("turns", "input", "cache_created", "cache_read", "output")
UNIT = 4e-6  # dollars of one fresh input token of Claude Opus: what `used` counts in
FAMILY = re.compile(r"(?:claude:)?claude-(opus|sonnet|haiku|fable)((?:-\d{1,3}(?!\d))*)")  # the version stops before a date


def ref_dollars(model, input, cache_created, cache_read, output):
    """The list price of one call in dollars: (input, output) or (input, output, cache write, cache read) per million
    tokens, a two-number price charging cache tokens at its input price; None when the model has no price."""
    price = _price(model)
    return None if price is None else _dollars(price, input, cache_created, cache_read, output)


def _price(model):
    return fc_config.PRICES.get(model) or fc_config.PRICES.get("claude:" + model)


def _dollars(price, input, cache_created, cache_read, output):
    if len(price) == 2:
        return ((input + cache_created + cache_read) * price[0] + output * price[1]) / 1e6
    return (input * price[0] + output * price[1] + cache_created * price[2] + cache_read * price[3]) / 1e6


def weight(model):
    """The price that weighs a model's tokens: its own, else its family's newest; None for no Claude family. A two-number
    price of a Claude model gets its cache prices by the family's built-in ratios to input."""
    price = _price(model) or _price(re.sub(r"(-\d{8})?(\[.*\])?$", "", model))
    family = FAMILY.match(model)
    if not family:
        return price
    if not price:
        key = _newest(fc_config.PRICES, family[1])
        price = key and _price(key.replace("claude:", "", 1))
    if price and len(price) == 2:
        base = fc_config.BUILTIN_PRICES[_newest(fc_config.BUILTIN_PRICES, family[1])]
        price = (*price, price[0] * base[2] / base[0], price[0] * base[3] / base[0])
    return price


def _newest(prices, family):
    """The key of the family's newest version in a price table, or None."""
    priced = [(tuple(map(int, m[2].split("-")[1:])), key) for key in prices
              for m in [FAMILY.match(key)] if m and m[1] == family]
    return max(priced)[1] if priced else None


def used_on(path, day):
    """The weighed tokens of a session and its subagents on one day; None when a model has no weight. A session log that is
    missing or unreadable raises; a subagent's is left out."""
    dollars = 0.0
    for n, log in enumerate(fc_sessions.with_subagents(path)):
        try:
            models = fc_sessions.by_model(log, day)
        except (OSError, ValueError, TypeError, AttributeError):
            if n:  # a subagent's log that is gone or damaged costs only itself
                continue
            raise
        for model, sums in models.items():
            if not any(sums.values()):  # `<synthetic>`: nothing used, nothing to weigh
                continue
            price = weight(model)
            if price is None:
                return None
            dollars += _dollars(price, **sums)
    return round(dollars / UNIT)


def countable(path, day):
    """`used_on`, and None for any log that cannot be counted, so an odd one costs only itself."""
    try:
        return used_on(path, day)
    except Exception:
        return None


def rows(proj: Path, runs=(), day=None, since=0) -> list[dict]:
    """The teammate sessions, then the run providers. `runs` are the project's run-end lines of the run history: when there are
    any, the providers total every run (run-cost.json holds only the latest); else run-cost.json is read.
    With `day` ("YYYY-MM-DD"), each teammate also has that day's tokens; "used", what all its sessions and their subagents used
    then, weighed (None when one cannot be counted); and "logged", whether it has a log. A damaged log then costs only its row.
    `since` (epoch) then leaves out the logs begun before it: those of an earlier project of the name."""
    proj = Path(proj)
    out = []
    crew = proj / "results" / "crew"
    records = []
    for f in sorted(crew.glob("*.json")) if crew.is_dir() else []:
        try:
            c = json.loads(f.read_text())
        except ValueError:
            continue
        if isinstance(c, dict) and "role" in c:
            records.append(c)
    records.sort(key=lambda c: c.get("started_at", ""))
    for c in records:
        row = {"name": c["name"], "role": c["role"], "model": c.get("model", ""),
               "started_at": c["started_at"], **dict.fromkeys(FIELDS, None), "note": "no session log"}
        brief = crew / (c["name"] + ".brief.md")
        day_tokens, logs, damaged = None, [], False
        try:
            log = fc_sessions.find_session(c.get("cwd"), c["started_at"], brief)
            if day:
                logs = fc_sessions.sessions_of(c.get("cwd"), brief, since)
                log = None if since and log not in logs else log
                day_tokens = fc_sessions.usage_on(log, day) if log else None
            u = fc_sessions.usage(log) if log else None
        except Exception:
            if not day:
                raise
            log, u, day_tokens, damaged = None, None, None, True
        if day:
            used = [] if damaged else [countable(l, day) for l in logs]
            row.update(day=day_tokens, used=sum(used) if used and None not in used else None, logged=damaged or bool(logs))
        if u:
            row.update({k: u[k] for k in FIELDS})
            row["model"] = u["model"] or row["model"]
            row["note"] = ""
        out.append(row)
    if runs:
        total_by = {}
        for r in runs:
            for name, v in (r.get("providers") or {}).items():
                t = total_by.setdefault(name, {"calls": 0, "tokens_in": 0, "tokens_out": 0, "runs": 0})
                t["runs"] += 1
                for k in ("calls", "tokens_in", "tokens_out"):
                    t[k] += v.get(k) or 0
        for name, v in sorted(total_by.items()):
            out.append({"name": name, "role": "run", "model": "", "turns": v["calls"], "input": v["tokens_in"], "cache_created": 0,
                        "cache_read": 0, "output": v["tokens_out"], "note": f"{v['runs']} runs"})
    rc = proj / "results" / "run-cost.json"
    if rc.exists() and not runs:
        try:
            run = json.loads(rc.read_text())
        except ValueError:
            run = {}
        for name, v in sorted(run.items()):
            if name == "total" or not isinstance(v, dict):
                continue
            out.append({"name": name, "role": "run", "model": "", "turns": v.get("calls"),
                        "input": v.get("tokens_in"), "cache_created": 0, "cache_read": 0,
                        "output": v.get("tokens_out"), "note": ""})
    return out


def priced(r):
    """(real, list) dollars of a teammate row: a Claude Code model's are list dollars, any other model's real ones. None when its
    session's model has no price; (0, 0) for a run provider or a teammate with no session."""
    if r["role"] == "run" or r["input"] is None:
        return (0.0, 0.0)
    d = ref_dollars(r["model"], r["input"], r["cache_created"], r["cache_read"], r["output"])
    return None if d is None else (0.0, d) if r["model"].startswith("claude") else (d, 0.0)


def total(rows) -> dict:
    t = {k: sum(r[k] or 0 for r in rows) for k in FIELDS}
    t["teammates"] = sum(1 for r in rows if r["role"] != "run")
    return t


def money(rows):
    """The teammates' dollars for a person to read (`~$` list prices, `$` real), `+?` when a model has no price."""
    ps = [priced(r) for r in rows]
    return fc_core.money(sum(p[0] for p in ps if p), sum(p[1] for p in ps if p)) + ("+?" if None in ps else "")


def render(rows) -> str:
    if not rows:
        return "cost  none"
    head = {"name": "name", "role": "role", "model": "model", "turns": "turns", "input": "input",
            "cache_created": "cache created", "cache_read": "cache read", "output": "output", "dollars": "dollars", "note": "note"}
    t = total(rows)
    tot = {"name": "total", "role": "", "model": "", "note": "", **t, "dollars": money(rows)}
    cells = [{k: fmt(r[k]) for k in head if k != "dollars"} | {"dollars": cell(r)} for r in rows] + [{k: fmt(tot[k]) for k in head}]
    w = {k: max(len(head[k]), *(len(c[k]) for c in cells)) for k in head}
    return "\n".join("  ".join(c[k].ljust(w[k]) for k in head).rstrip() for c in [head, *cells])


def cell(r):
    """A row's dollars: `~$` list price, `$` real dollars, `?` when its model has no price, `-` for a run provider or a teammate with no session."""
    p = priced(r)
    return "?" if p is None else "-" if r["role"] == "run" or r["input"] is None else fc_core.money(*p)


def fmt(v):
    if v is None:
        return "-"
    return str(v)
