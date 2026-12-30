"""`compose manager`: which accounts one manager and its team use, and on which machines its implementers may run. One record per manager, found by
the id in its environment (VAR) and applied to the environment of every compose command under it, so that all it starts inherits the choice."""
from __future__ import annotations  # the X | None annotations on /usr/bin/python3 3.9
import contextlib, fcntl, json, os, re, secrets, sys
from pathlib import Path
import fc_accounts, fc_config, fc_core, fc_herdr, fc_host

VAR = fc_host.MANAGER_VAR
ID = re.compile(r"m[0-9a-f]{16}")


def file() -> Path:
    return fc_accounts.file().with_name("managers.json")

def _is_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None

def _whole(record):
    return (all(p in fc_accounts.PROGRAMS and fc_accounts.ID.fullmatch(i) for p, i in record["accounts"].items())
            and ("machines" not in record or (isinstance(record["machines"], list) and record["machines"] != [] and all(map(fc_config.browser_host_ok, record["machines"])))))

def managers() -> dict:
    """{id: {"accounts": {program: account id}, "machines": [name, ...]}}, no `machines` for this Mac. A damaged record raises ValueError: read as no choice, it would bill another account unasked."""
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
    """The choice of a manager; both empty for one with none, an id in no record, and what is no id."""
    record = managers().get(manager_id, {}) if _is_id(manager_id) else {}
    return {"accounts": dict(record.get("accounts", {})), "machines": record.get("machines")}

def env(manager_id) -> dict[str, str]:
    """What the terminal of the manager is opened with."""
    return {VAR: manager_id, **{fc_accounts.PROGRAMS[p]: str(fc_accounts.home(i)) for p, i in read(manager_id)["accounts"].items()}}

def choice(manager_id) -> dict | None:
    """The choice as a person reads it, with the accounts' names; None for a manager with none."""
    got = read(manager_id)
    if not got["accounts"] and got["machines"] is None:
        return None
    names = {r["id"]: r["name"] for r in fc_accounts.accounts()}
    return {"accounts": {p: {"id": i, "name": names.get(i)} for p, i in got["accounts"].items()}, "machines": got["machines"]}

def claimed() -> dict:
    """What a claim adds to a project's manager record: this session's manager id, when it has one."""
    return {"id": os.environ[VAR]} if _is_id(os.environ.get(VAR)) else {}

def _restored(proj):
    """The manager id in the project's record, for a terminal that record or a teammate's record of the project names; else None."""
    pane = fc_core.session_id()
    if not pane or not file().exists():  # no manager on this Mac has a record: hooks ask this in every session
        return None
    record = fc_herdr.herdr_manager_record(proj)
    if not _is_id(record.get("id")):
        return None
    if record.get("session") == pane and not fc_herdr.herdr_elsewhere(record):
        return record["id"]
    for f in (Path(proj) / "results" / "crew").glob("*.json"):
        with contextlib.suppress(OSError, ValueError):
            if isinstance(mate := json.loads(f.read_text()), dict) and mate.get("pane") == pane:
                return record["id"]
    return None

def apply(proj=None) -> None:
    """Put the choice of this session's manager into the environment. An account's folder left there by an earlier choice goes when its program is back on `default`.
    A terminal that lost its environment, as after a restart of the Mac, finds its manager in the project `proj`. Without a manager nothing changes."""
    manager = os.environ.get(VAR) or (_restored(proj) if proj else None)
    if not manager:
        return
    chosen = read(manager)["accounts"]
    os.environ[VAR] = manager
    for program, var in fc_accounts.PROGRAMS.items():
        if program in chosen:
            os.environ[var] = str(fc_accounts.home(chosen[program]))
            for name in set(fc_accounts.SIGN_IN_VARS[program]) - set(fc_accounts.READ_BY_OTHERS):
                os.environ.pop(name, None)
        elif fc_accounts.holds(os.environ.get(var)):
            del os.environ[var]

def inherit(proj=None, quiet=False):
    """apply() for a command, which stops on a damaged record, or with `quiet` for a hook, which never fails the session it runs in."""
    try:
        apply(proj)
    except (ValueError, OSError) as e:
        if not quiet:
            sys.exit(str(e))

def for_command(a, hook):
    """inherit() for the parsed command `a`; not for the ones that start no agent and are how a person looks at or repairs what is wrong."""
    if a.cmd not in ("access", "account", "manager") and not (a.cmd == "doctor" and a.json):
        inherit(quiet=hook)

def _change(record, accounts, machines, any_machine=False):
    """Change `record` by the `<program>=<id>` words and the machine names given."""
    held = {r["id"]: r["program"] for r in fc_accounts.accounts()} if accounts else {}
    for word in accounts:
        program, _, account = word.partition("=")
        if program not in fc_accounts.PROGRAMS:
            raise ValueError(f"--account takes <program>=<id>, with {', '.join(fc_accounts.PROGRAMS)} as the program, not {word!r}.")
        if account == "default":
            record["accounts"].pop(program, None)
        elif held.get(account) == program:
            record["accounts"][program] = account
        else:
            raise ValueError(f"There is no {fc_accounts.ROWS[program]['name']} account {account!r}: see `compose account list`.")
    if bad := [m for m in machines if not fc_config.browser_host_ok(m)]:
        raise ValueError(f"{bad[0]!r} is not a machine: use `here` for this Mac, or a name ssh takes as a host.")
    if machines:
        record["machines"] = list(dict.fromkeys(machines))
    elif any_machine:
        record.pop("machines", None)

def new(accounts=(), machines=()):
    with _locked():
        records, manager_id, record = managers(), f"m{secrets.token_hex(8)}", {"accounts": {}}
        _change(record, accounts, machines)
        _save({**records, manager_id: record})
    return manager_id

def change(manager_id, accounts=(), machines=(), any_machine=False):
    with _locked():
        records = managers()
        _change(_find(records, manager_id), accounts, machines, any_machine)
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

USAGE = "new [--account <program>=<id>]... [--machine <name>]... | set <id> [--account <program>=<id>|<program>=default]... [--machine <name>]... [--any-machine] | show <id> [--json]"

def add_command(sub):
    s = sub.add_parser("manager", help="the accounts and machines one manager and its team use: " + USAGE)
    s.add_argument("action", choices=("new", "set", "show"))
    s.add_argument("id", nargs="?", help="set, show: the manager's id")
    s.add_argument("--account", action="append", default=[], metavar="PROGRAM=ID", help="new, set: the account a program runs on, by its id in `compose account list`, or `default` for the program's own sign-in (repeatable)")
    s.add_argument("--machine", action="append", default=[], metavar="NAME", help="new, set: a machine implementers may run on, `here` for this Mac; the ones named replace the list (repeatable)")
    s.add_argument("--any-machine", action="store_true", help="set: clear the list of machines")
    s.add_argument("--json", action="store_true", help="show: one JSON object (new prints one always)")
    s.set_defaults(fn=cmd_manager)

def cmd_manager(a):
    changes = bool(a.account or a.machine or a.any_machine)
    if (a.action == "new") != (a.id is None) or (a.action == "set") > changes or (a.action == "show" and changes) or (a.any_machine and (a.machine or a.action == "new")):
        sys.exit("usage: compose manager " + USAGE)
    try:
        if a.action != "show":
            fc_accounts._persons_own()
        if a.action == "new":
            made = new(a.account, a.machine)
            print(json.dumps({"id": made, "env": env(made)}))
        elif a.action == "set":
            change(a.id, a.account, a.machine, a.any_machine)
            print(f"changed: {a.id}. It counts from the next command; the manager itself changes account when it is started again.")
        else:
            _find(managers(), a.id)
            got = choice(a.id)
            if a.json:
                print(json.dumps({"id": a.id, "choice": got}))
            else:
                got = got or {"accounts": {}, "machines": None}
                print("\n".join([*(f"{p:<8}  {i['id']}  {i['name'] or ''}".rstrip() for p, i in got["accounts"].items()), f"machines  {', '.join(got['machines'] or ['this Mac'])}"]))
    except (ValueError, OSError) as e:
        sys.exit(str(e))
