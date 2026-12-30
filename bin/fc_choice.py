"""`compose manager`: which accounts one manager and its team use, and on which machines its implementers may run. One record per manager, found by
the id in its environment (VAR) and applied to the environment of every compose command under it, so that all it starts inherits the choice."""
from __future__ import annotations  # the X | None annotations on /usr/bin/python3 3.9
import contextlib, fcntl, json, os, re, secrets, sys
from pathlib import Path
import fc_accounts, fc_config, fc_core, fc_harness, fc_herdr, fc_host, fc_limits

VAR = fc_host.MANAGER_VAR
ID = re.compile(r"m[0-9a-f]{16}")
LOOKED = "COMPOSE_ACCOUNT_LOOKED"  # set where a choice was applied: a compose started from there no longer sees which folders the session's program began with
_began = None  # {variable: folder} of each program as this process was started, None when that says nothing (begin)
_found = None  # the conversation in the project's record this session's manager was found in by its pane, when the record names one


def file() -> Path:
    return fc_accounts.file().with_name("managers.json")

def _is_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None

def _whole(record):
    return (all(p in fc_accounts.PROGRAMS and fc_accounts.ID.fullmatch(i) for p, i in record["accounts"].items())
            and ("machines" not in record or (isinstance(record["machines"], list) and record["machines"] != [] and all(map(fc_config.browser_host_ok, record["machines"]))))
            and all(h in record["machines"] and fc_config.browser_host_ok(i) for h, i in record.get("ids", {}).items()))

def managers() -> dict:
    """{id: {"accounts": {program: account id}, "machines": [host, ...], "ids": {host: id}}}, no `machines` for this Mac, and `ids` as in named(). A damaged record raises ValueError: read as no choice, it would bill another account unasked."""
    try:
        records = json.loads(file().read_text())["managers"]
        if all(_is_id(m) and _whole(r) for m, r in records.items()):
            return records
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    raise ValueError(f"{file()} is not what compose wrote there: fix it or delete it.")

def _save(records):
    fc_core.atomic_write(file(), json.dumps({"managers": records}, indent=2) + "\n", keep_secrets=True)  # a machine's name is kept exactly

@contextlib.contextmanager
def _locked():
    """Held over a read and the write after it, so two commands at once lose no record."""
    file().parent.mkdir(parents=True, exist_ok=True)
    with open(file().with_name("managers.json.lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield

def read(manager_id) -> dict:
    """The choice of a manager as its record holds it; both empty for one with none, an id in no record, and what is no id."""
    record = managers().get(manager_id, {}) if _is_id(manager_id) else {}
    return {"accounts": dict(record.get("accounts", {})), "machines": record.get("machines"), **({"ids": record["ids"]} if "ids" in record else {})}

def _plain(host):
    return host.rsplit("@", 1)[-1]

def named(record) -> dict[str, str]:
    """{host: the id `fleet --machines` gives it} of the machines in a record: the host without its user, unless the record holds another."""
    return {h: record.get("ids", {}).get(h, _plain(h)) for h in record.get("machines") or ()}

def env(manager_id) -> dict[str, str]:
    """What the terminal of the manager is opened with."""
    return {VAR: manager_id, **{fc_accounts.PROGRAMS[p]: str(fc_accounts.home(i)) for p, i in read(manager_id)["accounts"].items()}}

def choice(manager_id) -> dict | None:
    """The choice as a person and the app read it, with the accounts' names and the machines' ids; None for a manager with none."""
    got = read(manager_id)
    if not got["accounts"] and got["machines"] is None:
        return None
    names = {r["id"]: r["name"] for r in fc_accounts.accounts()}
    return {"accounts": {p: {"id": i, "name": names.get(i)} for p, i in got["accounts"].items()}, "machines": list(named(got).values()) or None}

def began() -> dict:
    """The choice a run begins with, for its marker, {} when nothing is chosen: the accounts this process runs on, and its manager's machines."""
    if not _is_id(manager := os.environ.get(VAR)):
        return {}
    accounts = {p: i for p in fc_accounts.PROGRAMS if (i := fc_accounts.in_use(p))}
    record = {**read(manager), "accounts": accounts}
    return record if accounts or record["machines"] else {}

def differs(then) -> str:
    """What the choice of this session's manager, as its record holds it now, changed against `then`, a run's began(); "" for nothing. The order of the machines is no difference."""
    now = read(os.environ.get(VAR))
    hosts = lambda c: set(c.get("machines") or ["here"])
    shown = lambda c: ", ".join("this Mac" if i == "here" else i for i in named(c).values()) or "this Mac"
    on = lambda c, p: fc_accounts.called(i) if (i := c.get("accounts", {}).get(p)) else "its own sign-in"
    out = [f"its machines were {shown(then)} and are now {shown(now)}"] if hosts(then) != hosts(now) else []
    return "; ".join(out + [f"{fc_accounts.ROWS[p]['name']} was on {on(then, p)} and is now on {on(now, p)}" for p in fc_accounts.PROGRAMS
                            if then.get("accounts", {}).get(p) != now["accounts"].get(p)])

def same_conversation(held, mine=None) -> bool:
    """Whether the conversation a record holds can be this session's: a closed pane's number is given out again. Unknown on either side counts as yes.
    `mine` is {program: id} as a hook's input tells it; else the environment does."""
    mine = fc_harness.conversations() if mine is None else mine
    return not mine or not isinstance(held, dict) or not held.get("value") or mine.get(held.get("agent")) == held["value"]

def claimed(record=None) -> dict:
    """What a claim adds to a project's manager record: this session's manager id. Without one, it takes out the id in `record` that another conversation left."""
    if _is_id(os.environ.get(VAR)):
        return {"id": os.environ[VAR]}
    return {"id": None} if record and record.get("id") and not same_conversation(record.get("conversation")) else {}

def teammate_in(proj, pane) -> bool:
    """Whether a teammate of the project that was not closed has its record in the pane."""
    for f in (Path(proj) / "results" / "crew").glob("*.json"):
        with contextlib.suppress(OSError, ValueError):
            if isinstance(mate := json.loads(f.read_text()), dict) and mate.get("pane") == pane and not mate.get("closed"):
                return True
    return False

def _restored(proj):
    """The manager id in the project's record, for a terminal that record or a teammate's record of the project names; else None."""
    pane = fc_core.session_id()  # each herdr session numbers its panes from w1:p1, and a closed teammate's number is given out again
    if not pane:
        return None
    record = fc_herdr.herdr_manager_record(proj)
    if not _is_id(record.get("id")) or fc_herdr.herdr_elsewhere(record):
        return None
    if record.get("session") == pane and same_conversation(record.get("conversation")):
        global _found
        _found = record.get("conversation")
        return record["id"]
    return record["id"] if teammate_in(proj, pane) else None

def hand_over(manager_id, env):
    """Put the environment `env` under another manager, None for one without an id: its id alone, which the next compose command or apply() turns into its accounts."""
    fc_accounts.leave(env, keys=not manager_id)
    env.pop(VAR, None)
    if _is_id(manager_id):
        env[VAR] = manager_id

def _teammates_project():
    """The manager record of the project a session with a role works for, by the variables its terminal was given; {} for any other session."""
    role, repo, project = (os.environ.get(k) for k in ("COMPOSE_ROLE", "COMPOSE_REPO", "COMPOSE_PROJECT"))
    return fc_herdr.herdr_manager_record(Path(repo) / ".compose" / project) if role and repo and project else {}

def apply(proj=None) -> None:
    """Put the choice of this session's manager into the environment. An account's folder left there by an earlier choice goes when its program is back on `default`.
    A terminal that lost its environment, as after a restart of the Mac, finds its manager in the project `proj`. Without a manager nothing changes.
    A teammate goes by the manager that holds its project now, whichever one it was started under: that one pays."""
    if VAR not in os.environ and not file().exists():  # hooks ask this in every session
        return
    if not proj and (record := _teammates_project()) and record.get("id") != os.environ.get(VAR):
        hand_over(record.get("id"), os.environ)
    manager = os.environ.get(VAR) or (_restored(proj) if proj else None)
    if not manager:
        return
    chosen = read(manager)["accounts"]
    os.environ.update({VAR: manager, LOOKED: "1"})
    for program, var in fc_accounts.PROGRAMS.items():
        if program in chosen:
            os.environ[var] = str(fc_accounts.home(chosen[program]))
            for name in set(fc_accounts.SIGN_IN_VARS[program]) - set(fc_accounts.READ_BY_OTHERS):
                os.environ.pop(name, None)
        elif fc_accounts.holds(os.environ.get(var)):
            del os.environ[var]

def inherit(proj=None, quiet=False):
    """apply() for a command, which stops on a damaged record, or with `quiet` goes on, for a hook, which never fails the session it runs in, and for a report that starts no agent."""
    try:
        apply(proj)
    except (ValueError, OSError) as e:
        if not quiet:
            sys.exit(str(e))

def for_command(a, quiet):
    """inherit() for the parsed command `a`, and tell(); not for the ones that start no agent and are how a person looks at or repairs what is wrong."""
    if a.cmd not in ("access", "account", "manager") and not (a.cmd == "doctor" and a.json):
        inherit(quiet=quiet)
        if not quiet:
            tell()

def begin():
    """Keep the folders this process was started with, before a choice is applied: those the program of its session really runs on."""
    global _began, _found
    _found, _began = None, None if LOOKED in os.environ else {v: os.environ.get(v) for v in fc_accounts.PROGRAMS.values()}

def mismatch(program, session, hook=False) -> str | None:
    """What the agent of the conversation `session` is told, once, when its `program` runs on another account than the one chosen for it: a pane the terminal
    host rebuilt after a restart of the Mac has lost its folder, and a running program never changes account. A teammate is judged by the manager that holds its project, also where apply() could not follow it.
    Where it cannot be kept that it was said, as in a sandbox, only the `hook` says it: a command would repeat it every time."""
    if _found and _found != {"agent": program, "value": session}:  # a hook has no conversation in its environment, so only its input says that the pane's number was given out again
        return None
    session = re.sub(r"[^\w-]", "", session or "")
    if _began is None or program not in fc_accounts.PROGRAMS or not session or (VAR not in os.environ and not file().exists()):
        return None
    ran, project = fc_accounts.in_use(program, _began), _teammates_project()
    manager = os.environ.get(VAR) or project.get("id")
    if not manager and not (project and ran):
        return None
    told = fc_config.CONFIG_PATH.parent / "account-told" / session
    try:
        chosen = read(manager)["accounts"].get(program, "")
    except (ValueError, OSError):  # a damaged record: a command has stopped on it, and a hook never does
        return None
    if ran == chosen:
        with contextlib.suppress(OSError):
            told.unlink(missing_ok=True)  # so that the same conversation hears it again after the next restart
        return None
    try:
        if told.exists() and told.read_text() == f"{ran} {chosen}":
            return None
        told.parent.mkdir(parents=True, exist_ok=True)
        fc_core.atomic_write(told, f"{ran} {chosen}")  # never through a link: agents can write there
    except (ValueError, OSError):  # not kept, or what stands there is no text
        if not hook:
            return None
    on = lambda account: f"the account {fc_accounts.called(account)}" if account else "its own sign-in"
    return (f"compose: {fc_accounts.ROWS[program]['name']} in this session runs on {on(ran)}, but {on(chosen)} is chosen for it, so its work is billed to the wrong account. "
            "A running program cannot change its account: it must be started again from Compose, not by hand in this terminal. Tell the person.")

def tell():
    """mismatch() of the program that ran this command, on stderr. With the conversations of two programs in the environment nobody knows which one did."""
    mine = fc_harness.conversations()
    if len(mine) == 1 and (said := mismatch(*next(iter(mine.items())))):
        print(said, file=sys.stderr)

MARK = "compose-kept:"  # before the shell's answer, as startup files print text of their own

def check_shell(homes):
    """Raise ValueError when a new terminal would not keep the accounts in `homes` ({program: folder}): the shell reads its startup files after compose set
    the variables, and one they export wins. The shell is started as a terminal starts it and answers with the NAMES of the variables that changed, never a
    value. One that does not answer in time is said, and holds nothing up."""
    want = {}
    for program, folder in homes.items():
        want.update({fc_accounts.PROGRAMS[program]: str(folder), **dict.fromkeys(fc_accounts.SIGN_IN_VARS[program], "")})
    want.pop("OPENAI_API_KEY", None)  # Codex's turns read CODEX_API_KEY or the account's sign-in, never this one, which many people export for other tools
    if not want:
        return
    given = {k: os.environ[k] for k in ("USER", "LOGNAME", "SHELL", "TERM", "LANG", "TMPDIR", "ZDOTDIR", "XDG_CONFIG_HOME") if k in os.environ}
    asks = "; ".join(f'[ "${v}" = "$COMPOSE_WANT_{v}" ] || printf " %s" {v}' for v in want)
    def found(line):
        said = line.decode(errors="replace").partition(MARK)[2].split()
        return [v for v in want if v in said] if said[-1:] == ["end"] else None
    changed = fc_limits.talk([os.environ.get("SHELL") or "/bin/zsh", "-l", "-i", "-c", f"printf '\\n{MARK}'; {asks}; printf ' end\\n'"], b"", found,
                             {**given, **fc_host.pane_env(), **want, **{f"COMPOSE_WANT_{v}": to for v, to in want.items()}}, fc_limits.SHELL + fc_limits.GRACE, watched=False)
    names = " and ".join(fc_accounts.ROWS[p]["name"] for p in homes)
    if changed is None:
        print(f"Your shell did not answer in {fc_limits.SHELL} seconds, so compose could not check that its startup files leave the account of {names} as chosen.", file=sys.stderr)
    elif changed:
        raise ValueError(f"Your shell's startup files set {', '.join(changed)}, so {names} would not run on the chosen account in a new terminal. Take that out of them, such as ~/.zshrc, then try again.")

def _choose(chosen, accounts):
    """Change `chosen`, a record's accounts, by the `<program>=<id>` words."""
    held = {r["id"]: r["program"] for r in fc_accounts.accounts()} if accounts else {}
    for word in accounts:
        program, _, account = word.partition("=")
        if program not in fc_accounts.PROGRAMS:
            raise ValueError(f"--account takes <program>=<id>, with {', '.join(fc_accounts.PROGRAMS)} as the program, not {word!r}.")
        if account == "default":
            chosen.pop(program, None)
        elif held.get(account) == program:
            chosen[program] = account
        else:
            raise ValueError(f"There is no {fc_accounts.ROWS[program]['name']} account {account!r}: see `compose account list`.")

def _meant(held, accounts, machines, chosen):
    """`machines` as `chosen` returns them, for a manager whose accounts `held` the words `accounts` change. Not under the lock: a machine may take long to answer."""
    if bad := [m for m in machines if not fc_config.browser_host_ok(m)]:
        raise ValueError(f"{bad[0]!r} is not a machine: use `here` for this Mac, or a name ssh takes as a host.")
    after = dict(held)
    _choose(after, accounts)
    return chosen(machines, after) if machines else {}

def _change(record, accounts, machines):
    """Change `record` by the `<program>=<id>` words and the machines, {host: id}."""
    _choose(record["accounts"], accounts)
    if machines:
        for key in ("machines", "ids"):
            record.pop(key, None)
        if list(machines) != ["here"]:  # this Mac alone is what no list means
            record["machines"] = list(machines)
            if ids := {h: i for h, i in machines.items() if i != _plain(h)}:
                record["ids"] = ids
    check_shell({p: fc_accounts.home(i) for p, i in record["accounts"].items() if f"{p}={i}" in accounts})

def new(accounts, machines, chosen):
    machines = _meant({}, accounts, machines, chosen)
    with _locked():
        records, manager_id, record = managers(), f"m{secrets.token_hex(8)}", {"accounts": {}}
        _change(record, accounts, machines)
        _save({**records, manager_id: record})
    return manager_id

def change(manager_id, accounts, machines, chosen):
    machines = _meant(_find(managers(), manager_id)["accounts"], accounts, machines, chosen)
    with _locked():
        records = managers()
        _change(_find(records, manager_id), accounts, machines)
        _save(records)

def _find(records, manager_id):
    if manager_id not in records:
        raise ValueError(f"There is no manager {manager_id}.")
    return records[manager_id]

def remove_account(account_id):
    """Remove an account and return [(manager id, program)] of the managers that used it, now on `default`. They move first, so none ever names an account
    that is gone, and move back when the account could not be removed. The lock is held throughout: no manager can pick the account meanwhile."""
    with _locked():
        before = managers()
        fc_accounts._find(fc_accounts.accounts(), account_id)
        moved = [(m, p) for m, r in before.items() for p, i in r["accounts"].items() if i == account_id]
        if moved:
            _save({m: {**r, "accounts": {p: i for p, i in r["accounts"].items() if i != account_id}} for m, r in before.items()})
        try:
            fc_accounts.remove(account_id)
        except BaseException:
            if moved and any(r["id"] == account_id for r in fc_accounts.accounts()):
                _save(before)
            raise
    return moved

USAGE = "new [--account <program>=<id>]... [--machine <name>]... | set <id> [--account <program>=<id>|<program>=default]... [--machine <name>]... | show <id> [--json]"

def add_command(sub, chosen):
    """`chosen(names, accounts)` returns {host: id} of the machines a person names, and raises ValueError when one is not ready. It lives in a higher module."""
    s = sub.add_parser("manager", help="the accounts and machines one manager and its team use: " + USAGE)
    s.add_argument("action", choices=("new", "set", "show"))
    s.add_argument("id", nargs="?", help="set, show: the manager's id")
    s.add_argument("--account", action="append", default=[], metavar="PROGRAM=ID", help="new, set: the account a program runs on, by its id in `compose account list`, or `default` for the program's own sign-in (repeatable)")
    s.add_argument("--machine", action="append", default=[], metavar="NAME", help="new, set: a machine implementers may run on, `here` for this Mac; the ones named replace the list, and `here` alone clears it (repeatable)")
    s.add_argument("--json", action="store_true", help="show: one JSON object (new prints one always)")
    s.set_defaults(fn=cmd_manager, chosen=chosen)

def cmd_manager(a):
    changes = bool(a.account or a.machine)
    if (a.action == "new") != (a.id is None) or (a.action == "set") > changes or (a.action == "show" and changes):
        sys.exit("usage: compose manager " + USAGE)
    try:
        if a.action != "show":
            fc_accounts._persons_own()
        if a.action == "new":
            made = new(a.account, a.machine, a.chosen)
            print(json.dumps({"id": made, "env": env(made)}))
        elif a.action == "set":
            change(a.id, a.account, a.machine, a.chosen)
            print(f"changed: {a.id}. It counts from the next command; the manager itself changes account when it is started again.")
        else:
            _find(managers(), a.id)
            got = choice(a.id)
            if a.json:
                print(json.dumps({"id": a.id, "env": env(a.id), "choice": got}))
            else:
                got = got or {"accounts": {}, "machines": None}
                print("\n".join([*(f"{p:<8}  {i['id']}  {i['name'] or ''}".rstrip() for p, i in got["accounts"].items()), f"machines  {', '.join(got['machines'] or ['this Mac'])}"]))
    except (ValueError, OSError) as e:
        sys.exit(str(e))
