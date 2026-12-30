"""`compose account`: more than one Claude Code, Codex or Grok account, each a config folder of its own that the program's own variable names.
The account a program is signed in to by itself is `default`: it is in no record and compose changes nothing about it."""
from __future__ import annotations  # the X | None annotations on /usr/bin/python3 3.9
import contextlib, fcntl, json, os, re, secrets, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path
import fc_accessfile, fc_core, fc_config, fc_harness, fc_mcp, fc_proc

ROWS = {"claude": {"name": "Claude Code", "exe": "claude", "home_env": "CLAUDE_CONFIG_DIR", "home": "~/.claude", "login": ("auth", "login")},
        **{k: fc_harness.HARNESSES[k] for k in ("codex", "grok")}}
PROGRAMS = {k: row["home_env"] for k, row in ROWS.items()}
ID = re.compile(r"a[0-9a-f]{16}")
# What an account shares with the person's own folder, by link; all else there (sign-in files, databases, live sessions) stays its own.
# Files too: Claude Code 2.1.358 and codex-cli 0.163.0 were both seen to write settings.json and config.toml through a link and keep it.
# Grok was not there to try: it is treated like Codex.
_LIKE_CODEX = ("sessions", "skills", "prompts", "plugins", "rules", "AGENTS.md", "config.toml", "hooks.json")
SHARED = {"claude": ("projects", "session-env", "file-history", "shell-snapshots", "todos", "paste-cache", "tasks", "plans", "transcripts",
                     "skills", "plugins", "commands", "agents", "rules", "output-styles", "CLAUDE.md", "settings.json", "keybindings.json"),
          "codex": _LIKE_CODEX, "grok": _LIKE_CODEX}
HISTORY = ("projects", "sessions")  # made in the person's own folder when missing, so an account's conversations are found there
KEYCHAIN_VAR = "CLAUDE_SECURESTORAGE_CONFIG_DIR"  # leads Claude Code to another folder's sign-in in the keychain
# By program: each would stand in for the account's own sign-in.
SIGN_IN_VARS = {"claude": ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", KEYCHAIN_VAR),
                "codex": ("CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_API_KEY"), "grok": ("XAI_API_KEY",)}
READ_BY_OTHERS = fc_core.READ_BY_OTHERS  # so they stay in compose's environment and are emptied only where the program starts (blanks)
LOGOUT = {"claude": ("auth", "logout"), "codex": ("logout",), "grok": ("logout",)}
LOGOUT_TIMEOUT = 30  # seconds


def _persons_own():
    # session_harness leaves pi out on purpose (its variable must not pick a `harnesses` block), but an agent in pi is an agent
    if os.environ.get("COMPOSE_ROLE") or os.environ.get("PI_CODING_AGENT") or fc_config.session_harness() is not None:
        raise ValueError("This is the person's to decide: in the Compose app, or in a terminal of their own.")

def file() -> Path:
    return fc_accessfile.access_file().with_name("accounts.json")

def root() -> Path:
    return fc_accessfile.access_file().with_name("accounts")

def home(account_id) -> Path:
    if not ID.fullmatch(account_id):  # it names a folder that `remove` deletes
        raise ValueError(f"There is no account {account_id}: see `compose account list`.")
    return root() / account_id

def holds(folder) -> bool:
    """Whether `folder`, what a program's variable names, is an added account's."""
    return bool(folder) and (root() in Path(folder).absolute().parents or root().resolve() in Path(folder).resolve().parents)

def program_of(model):
    """The program a model id runs in, None for one of pi's or OpenCode's."""
    return "claude" if model == "claude" or str(model).startswith("claude:") else fc_harness.harness_of(model)

def in_use(program, env=None) -> str:
    """The id of the added account `program` runs on here, or in the environment `env`, "" on its own sign-in."""
    folder = (os.environ if env is None else env).get(PROGRAMS.get(program, ""))
    return Path(folder).name if holds(folder) else ""

def called(account_id) -> str:
    """What the person calls an added account: its name, else its id."""
    with contextlib.suppress(ValueError):
        return next((r["name"] for r in accounts() if r["id"] == account_id and r["name"]), account_id)
    return account_id

def named_in_use(program) -> str:
    """`Claude Code account Work`, for a line that says what is started; "" on the program's own sign-in."""
    return f"{ROWS[program]['name']} account {called(account)}" if (account := in_use(program)) else ""

def leave(env, keys=True):
    """Take the added accounts out of the environment `env`: their folders, and with `keys` the keys emptied for them. The person's own sign-in counts there again."""
    held = [v for v in PROGRAMS.values() if holds(env.get(v))]
    for name in (*held, *((v for v in READ_BY_OTHERS if env.get(v) == "") if held and keys else ())):
        del env[name]

def blanks(program) -> dict:
    """{variable: ""} for a start of `program` on an added account: a new pane's own environment may hold a key that would stand in for the account's sign-in.
    A key others read too is emptied only when it is set here: an empty one would keep a project's .env from giving its tests theirs."""
    if not in_use(program):
        return {}
    return {v: "" for v in SIGN_IN_VARS[program] if v != KEYCHAIN_VAR and (v not in READ_BY_OTHERS or v in os.environ)}

def accounts() -> list[dict]:
    """[{"id", "program", "name"}], the name None until the person gives one. A damaged record raises ValueError: it is never read as none."""
    try:
        records = json.loads(file().read_text())["accounts"]
        if isinstance(records, list) and all(ID.fullmatch(r["id"]) and r["program"] in PROGRAMS and (r["name"] is None or isinstance(r["name"], str)) for r in records):
            return records
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    raise ValueError(f"{file()} is not what compose wrote there: fix it or delete it.")

@contextlib.contextmanager
def _changing():
    """The records, held so two commands at once lose none, and written when the block ends without an error."""
    file().parent.mkdir(parents=True, exist_ok=True)
    with open(file().with_name("accounts.json.lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        records = accounts()
        yield records
        fc_core.atomic_write(file(), json.dumps({"accounts": records}, indent=2) + "\n", keep_secrets=True)  # a name is kept exactly

def _find(records, account_id):
    found = next((r for r in records if r["id"] == account_id), None)
    if found is None:
        raise ValueError(f"There is no account {account_id}: see `compose account list`.")
    return found

def _first_state():
    """What a new Claude account's .claude.json starts with, from the person's own: no first-run questions and the folders they trust, never who they are."""
    try:
        own = json.loads((Path.home() / ".claude.json").read_text())
    except (OSError, ValueError):
        own = None
    own = own if isinstance(own, dict) else {}
    projects = own["projects"] if isinstance(own.get("projects"), dict) else {}
    return {**{k: own[k] for k in ("hasCompletedOnboarding", "theme") if k in own},
            "projects": {p: {"hasTrustDialogAccepted": True} for p, e in projects.items() if isinstance(e, dict) and e.get("hasTrustDialogAccepted") is True}}

def edit_state(path, change):
    """Change Claude Code's .claude.json `path` by `change(state)`, which returns whether there is anything to write. True when the file says so.
    Running sessions rewrite the file, so this takes the lock they take, and writes nothing when it cannot get it or the file moved meanwhile."""
    path = Path(path).resolve()
    lock, tmp = path.with_name(path.name + ".lock"), None
    for _ in range(50):
        try:
            lock.mkdir()
            break
        except FileExistsError:
            time.sleep(0.1)
        except OSError:
            return False
    else:
        return False
    try:
        before = path.read_bytes()
        state = json.loads(before)
        if not change(state):
            return True
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)  # mode 600: the file holds account details
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2)
        if path.read_bytes() != before:
            return False
        os.replace(tmp, path)
        tmp = None
        return True
    except (OSError, ValueError, AttributeError, TypeError):  # the last two: a file of another shape
        return False
    finally:
        if tmp:
            os.unlink(tmp)
        lock.rmdir()

def _share_framelink(state):
    """Put compose's own Framelink server, which every design role reads Figma through, into the account's .claude.json `state` when the person has it. What is
    written is compose's text and never theirs: an entry of theirs with anything more in it may hold a token, and is left out."""
    try:
        if not fc_mcp.is_framelink(json.loads((Path.home() / ".claude.json").read_text())["mcpServers"][fc_mcp.FRAMELINK]):
            return
    except (OSError, ValueError, KeyError, TypeError):
        return
    def change(own):
        servers = own.get("mcpServers") or {}
        if fc_mcp.is_framelink(servers.get(fc_mcp.FRAMELINK)):
            return False
        own["mcpServers"] = {**servers, fc_mcp.FRAMELINK: fc_mcp.framelink_entry()}
        return True
    if not edit_state(state, change):
        print(f"compose could not write {state}, so Framelink, which design roles read Figma through, may be missing in this account.", file=sys.stderr)

def prepare(program, home):
    """Make the account's folder `home`, or repair it: each SHARED name leads to the person's own, and a Claude account has compose's Framelink server. What the account holds itself is left alone:
    the names of those the person has too are returned."""
    kept = []
    home, own = Path(home), Path(os.path.expanduser(ROWS[program]["home"]))
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    for name in SHARED[program]:
        link, target = home / name, own / name
        if name in HISTORY:
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not target.exists() or (link.is_symlink() and os.readlink(link) == str(target)):
            continue
        if link.is_symlink():
            link.unlink()
        elif link.is_dir() and not any(link.iterdir()):
            link.rmdir()
        elif link.exists():
            kept.append(name)
            continue
        link.symlink_to(target)
    if program == "claude":
        if not (state := home / ".claude.json").exists():
            fc_core.atomic_write(state, json.dumps(_first_state(), indent=2), keep_secrets=True)  # a path is kept exactly
        _share_framelink(state)
    return kept

def env_of(program, account_id):
    """This environment for a command that asks or changes the account's sign-in: its folder, and no variable that would stand in for the sign-in.
    All of them spell the folder alike: Claude Code names its keychain entry by a hash of that text."""
    row = ROWS[program]
    env = {k: v for k, v in os.environ.items() if not any(k in names for names in SIGN_IN_VARS.values())}
    return {**env, **row.get("env", {}), row["home_env"]: str(home(account_id))}

def _run(account, words, started=None, timeout=None, **kw):
    """The exit code of the account's program run with `words`; its pid is in the list `started` while it runs. Every sign-in and sign-out goes through here, so none runs without the folder variable, which
    would reach the person's own sign-in."""
    started = [] if started is None else started
    with subprocess.Popen([ROWS[account["program"]]["exe"], *words], env=env_of(account["program"], account["id"]), **kw) as p:
        started.append(p.pid)
        try:
            return p.wait(timeout)
        except BaseException:
            p.kill()
            raise
        finally:
            started.remove(p.pid)

def _sign_out(account):
    """Run the program's own sign-out before the account's folder goes: after that nothing can reach a sign-in kept in the keychain."""
    if (folder := home(account["id"])).is_symlink():
        raise ValueError(f"{folder} is a link, which compose never makes: it may lead to your own sign-in, so nothing was removed.")
    try:
        done = _run(account, LOGOUT[account["program"]], timeout=LOGOUT_TIMEOUT, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    except (OSError, subprocess.TimeoutExpired):
        done = False
    if not done:
        print(f"{ROWS[account['program']]['name']} could not sign this account out: its sign-in may still be stored on this Mac.", file=sys.stderr)

def _ready(account):
    """Before a sign-in: the program is there, and so is the account's folder."""
    row = ROWS[account["program"]]
    if not shutil.which(row["exe"]):
        raise ValueError(f"{row['name']} is not installed: there is no `{row['exe']}` on PATH.")
    for name in prepare(account["program"], folder := home(account["id"])):
        print(f"{folder / name} is this account's own, so it does not share your {row['home']}/{name}. To share yours, move it away and sign in again.", file=sys.stderr)

def _sign_in(account, started=None):
    """Run the program's own sign-in against the account's folder, in this terminal. compose sees no token."""
    row = ROWS[account["program"]]
    if _run(account, row["login"], started):
        raise ValueError(f"The sign-in to {row['name']} did not finish.")

def add(program, name=None):
    accounts()  # a damaged record stops here, before the person signs in
    account = {"id": f"a{secrets.token_hex(8)}", "program": program, "name": name}
    started, running = False, []
    def undo():
        """Leave nothing of the account, unless it was recorded: then it is the person's. No signal cuts it short: a sign-in whose folder is gone can never be signed out."""
        before = {sig: signal.signal(sig, signal.SIG_IGN) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        try:
            with contextlib.suppress(ValueError):
                if account in accounts():
                    return
            try:
                if not started:
                    return
                with contextlib.suppress(OSError, ValueError):  # the terminal may be gone
                    print(f"Signing out of {ROWS[program]['name']} again, which can take {LOGOUT_TIMEOUT} seconds.", file=sys.stderr, flush=True)
                _sign_out(account)
            finally:
                shutil.rmtree(home(account["id"]), ignore_errors=True)
        finally:
            for sig, handler in before.items():
                signal.signal(sig, handler or signal.SIG_DFL)
    def ended():
        """undo() where a SIGTERM or SIGHUP ends this process, such as a closed terminal: no `except` below runs then."""
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, signal.SIG_IGN)  # a second one must not cut the sign-out short
        fc_proc.end_children(running)  # else the sign-in, still running, could store one after the sign-out
        with contextlib.suppress(Exception):  # the terminal a warning goes to may be gone
            undo()
    fc_proc.HOOKS[account["id"]] = ended
    try:
        _ready(account)
        started = True  # from here a sign-in may be stored, also when it is cut short or fails
        _sign_in(account, running)
        with _changing() as records:
            records.append(account)
    except BaseException:  # a Ctrl-C in the sign-in too
        undo()
        raise
    finally:
        fc_proc.HOOKS.pop(account["id"], None)
    return account

def rename(account_id, name):
    with _changing() as records:
        _find(records, account_id)["name"] = name

def remove(account_id):
    with _changing() as records:
        account = _find(records, account_id)
        _sign_out(account)
        records.remove(account)
        if (folder := home(account_id)).exists():
            shutil.rmtree(folder)  # it takes a link away, never what the link leads to

USAGE = "list [--json] | add claude|codex|grok [--name <name>] | signin <id> | rename <id> <name> | remove <id>"
WORDS = {"list": 0, "add": 1, "signin": 1, "rename": 2, "remove": 1}  # how many words follow each action

def add_command(sub, remove, signed_in):
    """`remove(id)` removes an account and returns the managers it moved to `default`; `signed_in(account)` runs after a sign-in. Both live in higher modules."""
    s = sub.add_parser("account", help="the Claude Code, Codex and Grok accounts on this Mac: " + USAGE)
    s.add_argument("action", choices=WORDS)
    s.add_argument("words", nargs="*", help="add: the program; signin, remove: the account's id; rename: its id and the new name")
    s.add_argument("--name", help="add: what to call the account")
    s.add_argument("--json", action="store_true", help="list: one JSON list")
    s.set_defaults(fn=cmd_account, remove=remove, signed_in=signed_in)

def cmd_account(a):
    if len(a.words) != WORDS[a.action] or (a.action == "add" and a.words[0] not in PROGRAMS):
        sys.exit("usage: compose account " + USAGE)
    try:
        if a.action == "list":
            held = accounts()
            rows = [r for p in PROGRAMS for r in ({"id": "default", "program": p, "name": None}, *(x for x in held if x["program"] == p))]
            print(json.dumps(rows) if a.json else "\n".join(f"{r['id']:<17}  {r['program']:<6}  {r['name'] or ''}".rstrip() for r in rows))
            return
        _persons_own()
        if a.action == "add":
            account = add(a.words[0], a.name)
            a.signed_in(account)
            print(f"added: {account['id']}")
        elif a.action == "signin":
            _ready(account := _find(accounts(), a.words[0]))
            _sign_in(account)
            a.signed_in(account)
            print(f"signed in: {a.words[0]}")
        elif a.action == "rename":
            rename(*a.words)
            print(f"renamed: {a.words[0]}")
        else:
            moved = a.remove(a.words[0])
            print(f"removed: {a.words[0]}")
            if moved:
                print(f"back on {ROWS[moved[0][1]]['name']}'s own sign-in: {', '.join(m for m, _ in moved)}")
    except (ValueError, OSError) as e:
        sys.exit(str(e))
