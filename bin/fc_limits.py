"""How much of each subscription is used: Claude Code and Codex are asked by starting them and asking for their limits, which sends
no prompt and spends nothing, and OpenRouter for the workspace key's credit. The answers stand in limits.json for FRESH seconds.
The programs' other replies name the account: they are read past, and only the fields named here are kept. Imports only lower modules."""

import contextlib, datetime, json, os, pwd, select, shutil, subprocess, tempfile, threading, time

import fc_accounts, fc_claude, fc_config, fc_core, fc_credit, fc_proc

FRESH = 300  # seconds an answer stands before the programs are asked again
DAY = 86400  # seconds after which an old answer says nothing
LIMIT = 14  # seconds for everything, the login shell included: the app waits 20
SHELL = 5  # of those, the seconds the login shell has to say its PATH
GRACE = 1  # the last seconds of a program's time, between asking it to end and ending it
LINE_MAX = 1 << 22  # bytes; a longer line is no answer
MARK = "compose-path:"  # what the login shell prints before its PATH, as startup files print text of their own

PROGRAMS = {
    "claude": (["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose", "--setting-sources", "",
                "--strict-mcp-config", "--no-session-persistence"],
               [{"type": "control_request", "request_id": "1", "request": {"subtype": "initialize"}},
                {"type": "control_request", "request_id": "2", "request": {"subtype": "get_usage"}}],
               lambda o: o.get("type") == "control_response" and get(o, "response", "request_id") == "2"),
    "codex": (["app-server", "--stdio"],
              [{"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "compose", "version": "1"}}},
               {"method": "initialized"},
               {"id": 2, "method": "account/rateLimits/read"}],
              lambda o: o.get("id") == 2 and ("result" in o or "error" in o)),
}

def get(o, *names):
    """The value under these names, one inside the other, or None where the reply has another shape."""
    for n in names:
        o = o.get(n) if isinstance(o, dict) else None
    return o

def number(x):
    """`x` when it is a usable number (no bool, no NaN, nothing out of any clock's range), else None."""
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and -1e12 < x < 1e12 else None

def word(x):
    """`x` when it is a short text that cannot be an address, else None."""
    return x if isinstance(x, str) and 0 < len(x) <= 40 and "@" not in x else None

def epoch(text):
    """ISO text as epoch seconds, or None."""
    try:
        return int(datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except (AttributeError, ValueError, OverflowError, OSError):
        return None

# ---------- asking a program ----------
def talk(argv, data, found, env, timeout, watched=True):
    """Start `argv` in the temporary folder, write `data` to its stdin, and return the first thing `found(line)` gives for a line it
    prints, or None. stdin stays open until then (closed earlier, the program may leave without an answer); with no `data` it is
    empty. The program is gone when this returns, about `timeout` seconds later at most, and so is what it left in its process group.
    `watched` ends what it was seen to start in groups of its own too. A login shell is not watched: its startup files may start an
    ssh-agent the person needs."""
    try:
        p = subprocess.Popen(argv, cwd=tempfile.gettempdir(), env=env, stdin=subprocess.PIPE if data else subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True)
    except OSError:
        return None
    fc_proc.RUNNING.add(p.pid)  # a Ctrl-C or a SIGTERM of compose ends it too
    if watched:
        fc_proc.watch(p.pid)
    end, answer, buf, gone = time.monotonic() + timeout - GRACE, None, b"", False
    try:
        if data:
            os.set_blocking(p.stdin.fileno(), False)  # a program that never reads cannot hold this; the few lines fit in the pipe
            p.stdin.write(data)
        while (left := end - time.monotonic()) > 0:
            if not select.select([p.stdout], [], [], 0 if gone else min(left, 0.1))[0]:
                if gone:  # and all it printed is read, though something it started still holds its stdout
                    break
                gone = p.poll() is not None
                continue
            chunk = os.read(p.stdout.fileno(), 1 << 16)
            if not chunk:
                break
            if answer is None:  # what comes after the answer is read, so the program is not held up on its way out, and dropped
                *lines, buf = (buf + chunk).split(b"\n")
                answer = next((a for a in map(found, lines) if a is not None), None)
                if len(buf) > LINE_MAX:
                    break
                if answer is not None and p.stdin:
                    p.stdin.close()
    except OSError:  # it left before it read what it was asked
        pass
    finally:
        try:
            for pipe in (p.stdin, p.stdout):
                if pipe:
                    pipe.close()
            try:
                p.wait(max(0, end - time.monotonic()) if answer is not None else 0)
            except subprocess.TimeoutExpired:
                fc_proc.kill_group(p.pid, p, grace=GRACE)
                p.wait()
            fc_proc.settle(p.pid, grace=GRACE)  # what it left running
        finally:
            fc_proc.RUNNING.discard(p.pid)
    return answer

def ask(argv, lines, answer, env, timeout=LIMIT):
    """Start `argv`, write it `lines` as JSON, and return the first JSON object it prints that `answer` accepts, or None."""
    def found(line):
        try:
            o = json.loads(line)
        except (ValueError, RecursionError):
            return None
        return o if isinstance(o, dict) and answer(o) else None
    return talk(argv, "".join(json.dumps(l) + "\n" for l in lines).encode(), found, env, timeout)

def login_path(env):
    """The PATH of the person's login shell, or None when it does not say within SHELL seconds. An app started from Finder has a bare PATH."""
    def found(line):
        return line.decode(errors="replace").partition(MARK)[2].strip() or None
    return talk([os.environ.get("SHELL") or "/bin/zsh", "-l", "-i", "-c", f"printf '\\n{MARK}%s\\n' \"$PATH\""], b"", found, env, SHELL + GRACE, watched=False)

# ---------- what they say ----------
def window(minutes, only, used, resets_at):
    """One window as the contract names it, or None when it does not say how much is used or its model's name is no word."""
    minutes, used, resets_at = number(minutes), number(used), number(resets_at)
    return None if used is None or only != word(only) else {"minutes": minutes, "only": only, "used": min(100, max(0, used)),
                                      "resets_at": None if resets_at is None else int(resets_at)}

def claude(reply):
    """{"plan", "windows"} from Claude Code's reply to get_usage, or None when it names no subscription limits (an API key, signed out)."""
    data = get(reply, "response", "response")
    if get(data, "rate_limits_available") is not True:
        return None
    limits = get(data, "rate_limits")
    models = get(limits, "model_scoped")
    said = [(300, None, get(limits, "five_hour")), (10080, None, get(limits, "seven_day"))]
    said += [(10080, get(m, "display_name") or "", m) for m in (models if isinstance(models, list) else [])]
    windows = [window(minutes, only, get(w, "utilization"), epoch(get(w, "resets_at"))) for minutes, only, w in said]
    return {"plan": word(get(data, "subscription_type")), "windows": [w for w in windows if w]}

def codex(reply):
    """The same from Codex's reply to account/rateLimits/read; None for an error reply."""
    limits = get(reply, "result", "rateLimits")
    if not isinstance(limits, dict):
        return None
    windows = [window(get(w, "windowDurationMins"), None, get(w, "usedPercent"), get(w, "resetsAt")) for w in (limits.get("primary"), limits.get("secondary"))]
    return {"plan": word(limits.get("planType")), "windows": [w for w in windows if w]}

def signed_out(name, reply):
    """Whether the reply says there is no subscription. Any other reply without limits, an offline one above all, is a failed ask."""
    if name == "claude":
        return get(reply, "response", "response", "rate_limits_available") is False
    return get(reply, "error", "code") in (-32600, -32601)  # the server refuses the request, or does not know it

def credit(timeout):
    """The workspace key's credit at OpenRouter, or None when it does not answer."""
    data = fc_credit.key(timeout=timeout)
    return {"limit": number(data.get("limit")), "remaining": number(data.get("limit_remaining")), "resets": word(data.get("limit_reset"))} if data else None

def ask_all(names):
    """{name: its answer} for these of "claude", "codex" and "openrouter", all asked at the same time; None for a program that is
    signed out or not installed, and no entry for one that gave no answer."""
    end, env, out = time.monotonic() + LIMIT, fc_claude.headless_env(), {}
    fc_accounts.leave(env)  # these are the limits of the person's own sign-in, also when a manager on an added account asks
    with contextlib.suppress(KeyError):  # without them Claude Code finds no sign-in, and a cron job has none
        user = pwd.getpwuid(os.getuid()).pw_name
        env.update({k: env.get(k) or user for k in ("USER", "LOGNAME")})
    jobs = {"openrouter": credit} if "openrouter" in names else {}
    programs = [n for n in names if n in PROGRAMS]
    paths = {n: env.get("PATH", "") for n in programs}
    if missing := [n for n in programs if not shutil.which(n, path=paths[n])]:
        login = login_path(env)
        paths.update(dict.fromkeys(missing, login))
    for n in programs:
        exe = paths[n] and shutil.which(n, path=paths[n])
        if exe:
            jobs[n] = lambda timeout, n=n, exe=exe: program(n, exe, {**env, "PATH": paths[n]}, timeout)
        elif paths[n]:
            out[n] = None  # not installed; with no login PATH nobody knows, so it is no answer
    def job(n):
        try:
            said = jobs[n](end - time.monotonic())
        except Exception:  # whatever a program or a server sends, the command goes on without it, and no error quotes it
            return
        if said is not None:
            out[n] = said or None
    threads = {n: threading.Thread(target=job, args=(n,), daemon=True) for n in jobs}
    for t in threads.values():
        t.start()
    for n, t in threads.items():  # `talk` keeps its own time and must finish ending its program; a stalled name lookup passes urlopen's timeout
        t.join(None if n in PROGRAMS else max(0, end - time.monotonic()))
    return dict(out)

def program(name, exe, env, timeout):
    """What a program says of its limits, {} when it says there is no subscription, None when it does not answer or could not find out."""
    argv, lines, answer = PROGRAMS[name]
    if name == "codex":  # these make it answer for an API key or a token instead of the person's own sign-in
        env = {k: v for k, v in env.items() if not k.startswith("OPENAI_") and k not in ("CODEX_API_KEY", "CODEX_ACCESS_TOKEN")}
    reply = ask([exe, *argv], lines, answer, env, timeout)
    if signed_out(name, reply):
        return {}
    said = {"claude": claude, "codex": codex}[name](reply)
    return said if said and said["windows"] else None

# ---------- limits.json ----------
def plan_fields(o):
    windows = o.get("windows")
    kept = [window(*(get(w, k) for k in ("minutes", "only", "used", "resets_at"))) for w in (windows if isinstance(windows, list) else [])]
    return {"plan": word(o.get("plan")), "windows": [w for w in kept if w]}

def credit_fields(o):
    return {"limit": number(o.get("limit")), "remaining": number(o.get("remaining")), "resets": word(o.get("resets"))}

def held(o, now, fields):
    """One record of limits.json with only the fields named here: when it was asked and, when it answered in the last day, the answer."""
    asked, answered = number(get(o, "asked")), number(get(o, "answered"))
    out = {"asked": int(asked) if asked is not None and asked <= now else 0}
    if answered is not None and 0 <= now - answered < DAY:
        out.update(answered=int(answered), **fields(o))
    return out

def as_of(record):
    """None when the last ask was answered, else when the answer shown was given."""
    return None if record["answered"] == record["asked"] else record["answered"]

def shown(w, now):
    """A window whose reset has passed since it was read starts anew, and nobody knows how much of it is used."""
    return {**w, "used": None, "resets_at": None} if w["resets_at"] is not None and w["resets_at"] <= now else w

def load(path, now):
    """limits.json as {program: record, "openrouter": {workspace: record}}; a missing or damaged file has no answers. The credit
    asked before auth.json last changed may be another key's, so it is left out."""
    try:
        file = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        file = None
    try:
        keyed = fc_config.AUTH_PATH.stat().st_mtime
    except OSError:
        keyed = 0
    credits = get(file, "openrouter")
    credits = {k: held(v, now, credit_fields) for k, v in (credits if isinstance(credits, dict) else {}).items()}
    return {**{n: held(get(file, n), now, plan_fields) for n in PROGRAMS},
            "openrouter": {k: r for k, r in credits.items() if r["asked"] >= keyed and now - r["asked"] < DAY}}

def read(now=None):
    """{"subscriptions": [...], "openrouter": {...} or None} as `compose usage --json` prints them, asking only for what was not
    asked in the last FRESH seconds. A failed ask counts as asked, and leaves the last answer standing with its `as_of`."""
    now, began = int(time.time() if now is None else now), time.monotonic()
    path, ws = fc_config.CONFIG_PATH.parent / "limits.json", fc_config.WORKSPACE
    def mine(file):
        return {**{n: file[n] for n in PROGRAMS}, **({"openrouter": file["openrouter"].get(ws, {"asked": 0})} if fc_config.OPENROUTER_KEY else {})}
    file = load(path, now)
    records = mine(file)
    due = [n for n, r in records.items() if now - r["asked"] >= FRESH]
    if due:
        said = ask_all(due)
        file = load(path, now + int(time.monotonic() - began) + 1)  # again: another compose may have written its answers meanwhile
        records = mine(file)
        for n in due:
            if n not in said:
                records[n]["asked"] = max(now, records[n]["asked"])
            elif not said[n]:
                records[n] = {"asked": now}
            elif records[n].get("answered", 0) <= now:
                records[n] = {"asked": now, "answered": now, **said[n]}
        file.update({n: records[n] for n in PROGRAMS})
        if "openrouter" in records:
            file["openrouter"][ws] = records["openrouter"]
        else:
            file["openrouter"].pop(ws, None)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fc_core.atomic_write(path, json.dumps(file))
        except OSError:  # a folder that cannot be written costs the cache, not the answer
            pass
    money = records.get("openrouter", {})
    return {"subscriptions": [{"program": n, "plan": r["plan"], "as_of": as_of(r), "windows": [shown(w, now) for w in r["windows"]]}
                              for n, r in ((n, records[n]) for n in PROGRAMS) if "answered" in r],
            "openrouter": {**{k: money[k] for k in ("limit", "remaining", "resets")}, "as_of": as_of(money)} if "answered" in money else None}
