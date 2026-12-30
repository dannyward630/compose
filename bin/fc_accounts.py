"""`compose account`: more than one Claude Code, Codex or Grok account, each a config folder of its own that the program's own variable names.
The account a program is signed in to by itself is `default`: it is in no record and compose changes nothing about it."""
from __future__ import annotations  # the X | None annotations on /usr/bin/python3 3.9
import contextlib, fcntl, json, os, re, secrets, shutil, subprocess, sys
from pathlib import Path
import fc_accessfile, fc_core, fc_config, fc_harness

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

def in_use(program) -> str:
    """The id of the added account `program` runs on here, "" on its own sign-in."""
    folder = os.environ.get(PROGRAMS.get(program, ""))
    return Path(folder).name if holds(folder) else ""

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

def prepare(program, home):
    """Make the account's folder `home`, or repair it: each SHARED name leads to the person's own. What the account holds itself is left alone:
    the names of those the person has too are returned."""
    kept = []
    home, own = Path(home), Path(os.path.expanduser(ROWS[program]["home"]))
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)
    for name in SHARED[program]:
        link, target = home / name, own / name
        if name in HISTORY:
            target.mkdir(parents=True, exist_ok=True)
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
    if program == "claude" and not (state := home / ".claude.json").exists():
        fc_core.atomic_write(state, json.dumps(_first_state(), indent=2), keep_secrets=True)  # a path is kept exactly
    return kept

def env_of(program, account_id):
    """This environment for a command that asks or changes the account's sign-in: its folder, and no variable that would stand in for the sign-in.
    All of them spell the folder alike: Claude Code names its keychain entry by a hash of that text."""
    row = ROWS[program]
    env = {k: v for k, v in os.environ.items() if not any(k in names for names in SIGN_IN_VARS.values())}
    return {**env, **row.get("env", {}), row["home_env"]: str(home(account_id))}

def _run(account, words, **kw):
    """The exit code of the account's program run with `words`. Every sign-in and sign-out goes through here, so none runs without the folder variable, which
    would reach the person's own sign-in."""
    return subprocess.run([ROWS[account["program"]]["exe"], *words], env=env_of(account["program"], account["id"]), **kw).returncode

def _sign_out(account):
    """Run the program's own sign-out before the account's folder goes: after that nothing can reach a sign-in kept in the keychain."""
    if (folder := home(account["id"])).is_symlink():
        raise ValueError(f"{folder} is a link, which compose never makes: it may lead to your own sign-in, so nothing was removed.")
    try:
        done = _run(account, LOGOUT[account["program"]], timeout=LOGOUT_TIMEOUT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0
    except (OSError, subprocess.TimeoutExpired):
        done = False
    if not done:
        print(f"{ROWS[account['program']]['name']} could not sign this account out: its sign-in may still be stored on this Mac.", file=sys.stderr)

def _sign_in(account):
    """Run the program's own sign-in against the account's folder, in this terminal. compose sees no token."""
    row = ROWS[account["program"]]
    if not shutil.which(row["exe"]):
        raise ValueError(f"{row['name']} is not installed: there is no `{row['exe']}` on PATH.")
    for name in prepare(account["program"], folder := home(account["id"])):
        print(f"{folder / name} is this account's own, so it does not share your {row['home']}/{name}. To share yours, move it away and sign in again.", file=sys.stderr)
    if _run(account, row["login"]):
        raise ValueError(f"The sign-in to {row['name']} did not finish.")

def add(program, name=None):
    accounts()  # a damaged record stops here, before the person signs in
    account = {"id": f"a{secrets.token_hex(8)}", "program": program, "name": name}
    signed_in = False
    try:
        _sign_in(account)
        signed_in = True
        with _changing() as records:
            records.append(account)
    except BaseException:  # a Ctrl-C in the sign-in too
        try:
            if signed_in:
                _sign_out(account)
        finally:
            shutil.rmtree(home(account["id"]), ignore_errors=True)
        raise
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
            _sign_in(account := _find(accounts(), a.words[0]))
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
