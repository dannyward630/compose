"""Which machine each task of a run is worked on (Spread), and one turn of an implementer on another Mac, reached over ssh. This side sends the task's files, gets back the ones the turn changed, and keeps the
rest: the tests, the commits, the board and the cost. `compose hostrun turn` (fc_hostrun) is the other side.

What goes: the files git knows, the files the read guard lets the model read, the guard itself, the prompt, the model id with its effort and time limit,
and the workspace's name. Never a key, a token or an environment: the programs, the sign-ins and the keys are that machine's own.
What comes back is one line: how the turn ended, what it cost, and the clone's files it created, changed or deleted. They are checked whole before the
first one is touched. The standard input of the turn's ssh stays open for as long as this side waits, and that side ends the turn once it closes."""
import base64, collections, hashlib, io, json, os, re, shlex, shutil, subprocess, tarfile, tempfile, threading, time, unicodedata, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import fc_accounts, fc_attempt, fc_choice, fc_claude, fc_config, fc_core, fc_harness, fc_models, fc_proc, fc_providers, fc_readguard, fc_vhost

HERE = "here"  # this Mac in a manager's list of machines
ANSWER = "compose-hostrun-answer "  # starts the one line that is an answer: a login shell may print a greeting, and an older compose its usage
BEAT, SILENCE = 5, 30  # seconds between two signs of life sent to the host, and without one until it takes the connection for dead
SEND_LIMIT = 1800  # seconds the copy may take
LONGEST = 900  # seconds: Claude Code's turn has this limit of its own, whatever the task's is
OPENCODE = ("opencode.json", "opencode.jsonc")  # the person's own, which a run copies into the clone (fc_implement.run_task), may hold a key
LOSSES = 5  # connections one task loses in a row, on whichever machines, before it ends: each of those turns may have been billed there
SPARE = 600  # seconds past the turn's own limit, which the host keeps, before this side gives up on the answer


class Lost(RuntimeError):
    """The connection to the machine died, or never came about (ssh exits 255): it says nothing of the turn."""


def pick(machines, live, own_account):
    """The one of `machines` a task is worked on: the one with the fewest `live` tasks ({machine: how many}), the first named on a tie. `own_account` says why
    its turns run on this Mac alone, "" when they may leave it. Raises ValueError with the sentence to show when none is allowed."""
    allowed = [m for m in machines if m == HERE or not own_account]
    if not allowed:
        raise ValueError(f"{own_account}, and this manager's implementers may not run on this Mac: allow this Mac for them, then run the task again." if own_account
                         else "No machine this manager's implementers may run on is ready for it: make one ready or allow another, then run the task again.")
    return min(allowed, key=lambda m: live.get(m, 0))


def stays(model, installs):
    """Why a task's turns with `model` run on this Mac alone, or "": a chosen account's sign-in is here, and so is the clone a package is installed in."""
    program = fc_accounts.program_of(model)
    if fc_accounts.in_use(program):
        return f"{fc_accounts.ROWS[program]['name']} runs on the account chosen for this manager, which is on this Mac alone"
    return "The task may install packages, which is done on this Mac alone" if installs else ""


class Spread:
    """Where one run's tasks are worked on: `machines` is {host as ssh takes it: the id the app knows it by}, HERE for this Mac. A task has one machine from
    `place` to `leave`. Nothing runs on a machine that is not named."""
    def __init__(self, machines):
        self.ids, self.machines = machines, list(machines)
        self.can = {h: set() for h in machines}  # the models each said it can run
        self.cannot, self.away = set(), set()  # (machine, model) it said no to; the machines that did not answer when last asked
        self.on, self.lock = {}, threading.Lock()  # task id -> the machine it is worked on now

    def name(self, host):
        """The id of a machine for a result file, None for this Mac."""
        return None if host == HERE else self.ids[host]

    def each(self, ask):
        """{machine: ask(machine)} of the other machines, all at once. A pause of the calling thread's task ends the asking too."""
        others = [h for h in self.machines if h != HERE]
        with ThreadPoolExecutor(max_workers=len(others) or 1, initializer=setattr, initargs=(fc_proc.TASK, "id", getattr(fc_proc.TASK, "id", None))) as pool:
            return dict(zip(others, pool.map(ask, others)))

    def refuses(self, host, models, loses):
        """Whether `host` cannot run `models`, asked for those it was not asked for yet, and said with why and what it `loses`."""
        new = sorted(set(models) - self.can[host])
        if why := new and problem(host, new, fc_config.WORKSPACE):
            fc_core.say(f"machine    {why} It gets {loses}.")
            return True
        self.can[host].update(new)
        return False

    def ready(self, host, model, look):
        """Whether `host` answers and can run `model`. It is asked only with `look`, when it was away, or for a model it was not asked for yet: that of a task that joined, or of a second fallback."""
        if (host, model) in self.cannot:
            return False
        if look or host in self.away or model not in self.can[host]:
            up = fc_vhost.reachable(host)
            with self.lock:
                back = up and host in self.away
                (self.away.discard if up else self.away.add)(host)
            if back:
                fc_core.say(f"machine    {host} answers again")
            if not up:
                return False
        if self.refuses(host, [model], f"no task on {model}"):
            if fc_vhost.reachable(host):  # else it went away while it was asked, which is no answer
                self.cannot.add((host, model))
            return False
        return True

    def start(self, repo, tasks, models):
        """Ask each machine once, for all the `models` that may leave this Mac, and leave out for the whole run the ones that cannot. Why none of the `tasks` can be worked on
        anywhere, or None."""
        models = [m for m in models if m and not stays(m, False)]
        out = self.each(lambda h: self.refuses(h, models, "no task of this run"))
        self.machines = [h for h in self.machines if not out.get(h)]
        whys = []
        for t in tasks:
            files = t.get("files") or []
            if fc_attempt.only_delete(t.get("delete"), files):  # it takes no turn
                return None
            try:
                pick(self.machines, {}, stays(t["model"], fc_readguard.installers(repo, files)))
                return None
            except ValueError as e:
                whys.append(str(e))
        return " ".join(dict.fromkeys(whys)) or None

    def place(self, meta, model, installs, lost=None):
        """(machine, "") for a task's turns with `model` from now on, and its name in `meta` for its results; (None, the sentence) and `meta` as it was when none may take them.
        `lost` is the machine it was on when the connection died: it stays there when that answers at once, and else goes to another that is ready. Only while there is none
        does it wait, for the first of them that answers again. Raises Paused or Stopped."""
        if lost and fc_vhost.reachable(lost):
            return lost, ""
        if lost:
            self.away.add(lost)
        tid, stay = meta["id"], stays(model, installs)
        until = time.time() + float(os.environ.get("COMPOSE_HOST_WAIT", fc_vhost.WAIT))
        while True:
            up = {} if stay else self.each(lambda h: self.ready(h, model, bool(lost)))
            with self.lock:
                self.on.pop(tid, None)
                try:
                    machine = self.on[tid] = pick([h for h in self.machines if up.get(h, True)], collections.Counter(self.on.values()), stay)
                    break
                except ValueError as e:
                    why = str(e)
            off = [h for h, ready in up.items() if not ready and (h, model) not in self.cannot]
            if not off:
                return None, why
            off = " and ".join(off)
            if time.time() >= until:
                return None, f"{off} did not answer in time, and no other machine this manager's implementers may run on can take the task: start it, then run the task again."
            fc_core.say(f"{tid} waiting on {off}")
            fc_proc.rest(float(os.environ.get("COMPOSE_HOST_POLL", fc_vhost.POLL)))
        meta["machine"] = self.name(machine)
        where = "this Mac" if machine == HERE else machine
        fc_core.say(f"{tid} machine {lost} stopped answering; the task goes on in a fresh session on {where}" if lost else f"{tid} machine its turns run on {where}")
        return machine, ""

    def leave(self, tid):
        with self.lock:
            self.on.pop(tid, None)


def spread():
    """The Spread of this session's manager, None when its implementers run on this Mac alone: no manager, or one that named no machines."""
    try:
        machines = fc_choice.named(fc_choice.read(os.environ.get(fc_choice.VAR)))
    except ValueError as e:
        raise SystemExit(str(e))
    return Spread(machines) if machines else None


def copy_name(wt):
    """The folder of the clone `wt` on the host. Two Macs may hold a clone at the same path, so this Mac is in it too."""
    wt = Path(wt).resolve()
    return re.sub(r"[^\w.-]", "-", wt.name) + "-" + hashlib.sha256(f"{uuid.getnode()}:{wt}".encode()).hexdigest()[:16]


def answered(text):
    """The object on the ANSWER line of what the host printed, or None: a line cut by a lost connection is none."""
    line = next((l for l in reversed(text.splitlines()) if l.startswith(ANSWER)), None)
    try:
        out = json.loads(line[len(ANSWER):]) if line else None
    except ValueError:
        return None
    return out if isinstance(out, dict) else None


def said(p):
    """What a failed ssh printed, for an error a person reads."""
    return fc_core.scrub(p.stderr.strip())[-300:] or f"ssh exited {p.returncode}"


def problem(host, models, workspace):
    """Why `host` cannot build with `models` under its own workspace `workspace`, in one sentence, or None. It makes no paid call and starts no agent."""
    p = fc_proc.run_limited(fc_vhost.ssh_argv(host, fc_vhost.login("exec " + shlex.join(["compose", "hostrun", "ready", *models, "--workspace", workspace]))), timeout=90)
    out = answered(p.stdout)
    if out and "problem" in out:
        why = out["problem"] and fc_core.scrub(str(out["problem"]))
    else:
        why = {255: "it does not answer over ssh", 124: "it did not answer in time",
               127: "compose is not installed there, or is not on the PATH of its login shell"}.get(p.returncode, "its compose is too old: run `compose update` there")
    return f"{host} cannot build: {why}." if why else None


def committed(root, name):
    """Whether the file `name` of the clone `root` is byte for byte the one HEAD holds. Never asked of the index: a run adds every file to it after a turn,
    and a mark or a filter there can hide a change."""
    held = fc_core.sh(["git", "ls-tree", "HEAD", "--", name], root, check=False).stdout.split()  # <mode> blob <id> <name>
    return len(held) > 2 and held[2] == fc_core.sh(["git", "hash-object", "--no-filters", "--", name], root, check=False).stdout.strip()


def pack(wt, request, allow, into):
    """Write the archive the host unpacks to the file `into`: `request.json`, the clone's files under `clone/`, and those of `allow` outside it under
    `beside/` with their whole path. An OpenCode config that is not the repository's own stays here. Returns the names of the clone's files."""
    root = Path(wt).resolve()
    there = [Path(f) for f in allow if Path(f).is_file() and (root in Path(f).parents or Path(f).name.casefold() not in OPENCODE)]
    names = {*fc_vhost.tracked(root), *(str(f.relative_to(root)) for f in there if root in f.parents)}
    names -= {n for n in names if n.casefold() in OPENCODE and not committed(root, n)}
    with tarfile.open(fileobj=into, mode="w:gz") as tar:
        data = json.dumps(request).encode()
        info = tarfile.TarInfo("request.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        for n in sorted(names):
            tar.add(root / n, arcname=f"clone/{n}", recursive=False)
        for f in there:
            if root not in f.parents:
                tar.add(f, arcname=f"beside{f}", recursive=False)
    into.seek(0)
    return names


def turn(host, wt, model, prompt, session, task, timeout):
    """fc_implement.implementer's turn, on `host`: the same (session, reply, tools, usage), the same RateLimited, PaymentRequired, TimeoutExpired and
    RuntimeError, and the same edits in the clone, whichever way it ended. When the connection dies it is Lost and the clone is as it was.
    `task` is not needed there: a turn on another machine has no terminal."""
    root, file = Path(wt).resolve(), fc_readguard.guard_file(wt)
    guard = json.loads(file.read_text()) if file.exists() else None
    if guard and guard.get("installers"):
        raise RuntimeError(f"this task installs packages, so its turn runs on this Mac and not on {host}")
    allow = guard["allow"] if guard else []
    name = copy_name(wt)
    sent_to = f"$HOME/.compose/build/{name}.{uuid.uuid4().hex}.sent"
    request = {"name": name, "clone": [str(wt), str(root)], "allow": guard and allow, "prompt": fc_core.scrub(prompt), "session": session,
               "model": model, "effort": fc_config.effort_for(model), "timeout": timeout, "workspace": fc_config.WORKSPACE}
    with tempfile.TemporaryFile() as archive:
        names = pack(wt, request, allow, archive)
        p = fc_proc.run(fc_vhost.ssh_argv(host, f'set -e; umask 077; mkdir -p "{sent_to}"; cd "{sent_to}"; tar -xzf -'), stdin=archive, timeout=SEND_LIMIT)
    if p.returncode:
        raise (Lost if p.returncode == 255 else RuntimeError)(f"copying the task to {host} failed: {said(p)}")
    p = held_open(fc_vhost.ssh_argv(host, fc_vhost.login(f'exec compose hostrun turn "{sent_to}/request.json"')), max(timeout or 0, LONGEST) + SPARE)
    out = answered(p.stdout)
    if out is None:
        raise (Lost if p.returncode == 255 else RuntimeError)(f"the turn on {host} ended without an answer: {said(p)}")
    try:
        usage = book(model, out)  # first: what it cost was billed, whatever becomes of its files
        ended, text, reply = out["ended"], fc_core.scrub(out["text"]), (out["session"], out["tools"])
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise RuntimeError(f"the turn on {host} gave an answer this compose cannot use: {type(e).__name__}: {e}")
    lost = ""  # why its files were not taken over: said with how the turn ended, never in its place, since the run waits on a rate limit and halts on a bill
    try:
        if guard and out["refused"]:
            with open(guard["log"], "a") as f:  # the run counts the guard's refusals here
                f.writelines(" ".join(line.splitlines()) + "\n" for line in out["refused"])
        place(wt, out["files"], out["gone"], names)
    except RuntimeError as e:
        lost = f"; {e}"
    except (KeyError, TypeError, ValueError, AttributeError, OSError, EOFError, tarfile.TarError) as e:
        lost = f"; nothing the turn changed was taken over: {type(e).__name__}: {e}"
    if ended == "RateLimited":
        raise fc_models.RateLimited(usage, text + lost)
    if ended == "PaymentRequired":
        raise fc_models.PaymentRequired(str(out.get("provider")), f"{text} (the account {host} uses){lost}")
    if ended == "TimeoutExpired":
        raise subprocess.TimeoutExpired(f"the turn on {host}{lost}", timeout or LONGEST)
    if ended != "ok" or lost:
        raise RuntimeError(f"{host}: {text if ended != 'ok' else 'the turn ended'}{lost}")
    return reply[0], text, reply[1], usage


def held_open(argv, limit):
    """fc_proc.run of `argv` with a standard input that stays open until it ended, and a byte on it every BEAT seconds. It closes with this process
    however that dies, and with ssh however that does; the bytes tell the host of a network that went away without a word."""
    r, w = os.pipe()
    over = threading.Event()
    def beat():
        while not over.wait(BEAT):
            try:
                os.write(w, b"\n")
            except OSError:
                return
    beating = threading.Thread(target=beat, daemon=True)
    beating.start()
    try:
        return fc_proc.run(argv, stdin=r, timeout=limit)
    finally:
        over.set()
        beating.join()
        os.close(r)
        os.close(w)


def book(model, out):
    """Add what the turn cost to this Mac's ledger, at this Mac's price where it has one for the model, and return the turn's usage."""
    usage, own = out["usage"], fc_claude.is_claude(model) or fc_harness.harness_of(model)
    if usage and not own:
        usage["cost"] = fc_providers.cost(model.removeprefix("pi:"), usage)
    for provider, r in out["ledger"].items():
        cost = usage["cost"] if usage and not own else r["cost"]
        fc_core.LEDGER.add(provider, r["tokens_in"], r["tokens_out"], cost if r["priced"] else None, r["calls"], r.get("reference"))
    return usage


def _private(part):
    """Whether a path's part is git's or compose's folder, as a file system that ignores case, or a character it does not show, reads it."""
    return part.casefold().encode("ascii", "ignore") in (b".git", b".compose")


def _fold(name):
    """`name` as the file system compares it: a Mac's takes upper and lower case, and the composed and decomposed forms of a letter, for one name."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def unreadable(error):
    """os.walk's onerror: a folder that cannot be read is an error, never an empty one."""
    raise error


def _why_not(root, member, name, others, gone, sent):
    """Why the entry `name` that came back may not touch the clone `root`, or None. `member` is its tar entry, None for a deletion. The three sets hold folded names."""
    parts = name.split("/")
    if "\0" in name or any(p in ("", ".", "..") for p in parts):
        return "is no path inside the clone"
    if any(map(_private, parts)):
        return "is git's or compose's own"
    path, above = root / name, ["/".join(parts[:i]) for i in range(1, len(parts))]
    if member is None:
        if any((root / a).is_symlink() for a in above):
            return "leads through a link"
        return None if _fold(name) in sent and not (path.is_dir() and not path.is_symlink()) else "was never sent"
    if member.issym():
        return "is a link: a turn on another machine may not make or change one"
    if not member.isreg():
        return "is not a file"
    if any(_fold(a) in others for a in above):
        return "leads through a file"
    if any(_fold(a) in gone for a in above):  # a file or a link that becomes a folder: nothing is under it yet
        return None
    if any((root / a).is_symlink() or (root / a).is_file() for a in above):
        return "leads through a link or a file"
    if path.is_dir() and not path.is_symlink():
        held = (Path(d, f) for d, dirs, files in os.walk(path, onerror=unreadable) for f in [*files, *(x for x in dirs if os.path.islink(os.path.join(d, x)))])
        return "is a folder that holds other files" if any(_fold(str(f.relative_to(root))) not in gone for f in held) else None
    return "is a file here that was never sent" if os.path.lexists(path) and _fold(name) not in sent else None


def place(wt, files, gone, sent):
    """Put what a turn changed into the clone `wt`: the base64 tar `files`, and the names `gone` it deleted, each of which must be in `sent`. Everything is
    checked, then written beside the clone, and only then moved in. One entry that may not be there refuses the whole with a RuntimeError, and an error
    or an interrupt on the way puts back what was moved: the clone is wholly changed or as it was."""
    root, gone = Path(wt).resolve(), sorted(set(gone))
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(files)), mode="r:gz") as tar:
        got = [(m, tar.extractfile(m).read() if m.isreg() else None) for m in tar.getmembers()]
    others, less, had = {_fold(m.name) for m, _ in got}, set(map(_fold, gone)), set(map(_fold, sent))
    bad = "one file came back twice" if len(others) != len(got) else next(
        (f"{name} {why}" for m, name in [*((m, m.name) for m, _ in got), *((None, n) for n in gone)] if (why := _why_not(root, m, name, others, less, had))), None)
    if bad:
        raise RuntimeError(f"nothing the turn changed was taken over: {bad}")
    fresh, undo = Path(tempfile.mkdtemp(prefix=f"{root.name}.back-", dir=root.parent)), []  # on the clone's own disk, so each file moves whole
    def folder(path):  # asked again just before each change, of the disk itself
        real = Path(os.path.realpath(path.parent))
        if real != root and root not in real.parents:
            raise RuntimeError(f"nothing the turn changed was taken over: {path.relative_to(root)} leads out of the clone")
    try:
        for i, (m, data) in enumerate(got):
            with open(fresh / str(i), "wb", opener=lambda f, flags: os.open(f, flags, 0o777 if m.mode & 0o100 else 0o666)) as f:  # less this Mac's umask, as git does
                f.write(data)
        for n, path in enumerate(root / name for name in [*gone, *(m.name for m, _ in got)]):
            if os.path.lexists(path):
                folder(path)
                undo.append(("aside", fresh / f"old{n}", path))  # each step is noted before it is made: an interrupt may come right after it
                os.rename(path, fresh / f"old{n}")
        for i, (m, _) in enumerate(got):
            path = root / m.name
            for d in reversed([d for d in path.parents if root in d.parents]):
                if not d.exists():
                    folder(d)
                    undo.append(("made", None, d))
                    d.mkdir()
            folder(path)
            undo.append(("in", fresh / str(i), path))
            os.rename(fresh / str(i), path)
    except BaseException as e:
        if stuck := put_back(undo):
            text = f"the clone is only partly as it was, and what could not be put back is in {fresh}: {'; '.join(stuck)}"
            if isinstance(e, Exception):
                raise RuntimeError(text) from e
            fc_core.say(text)
        else:
            shutil.rmtree(fresh, ignore_errors=True)
        raise
    shutil.rmtree(fresh, ignore_errors=True)


def put_back(undo):
    """Take back the steps of `place`, the last one first, whatever becomes of one of them. Returns a line for each that failed: (what, the file beside the
    clone, the path in it) names a step, and one that was noted but never made is left out."""
    stuck = []
    for what, beside, path in reversed(undo):
        try:
            if what == "aside" and os.path.lexists(beside):
                os.rename(beside, path)
            elif what == "made" and path.is_dir():
                path.rmdir()
            elif what == "in" and not beside.exists():
                path.unlink()
        except OSError as e:
            stuck.append(f"{path} is {beside.name} there ({e.strerror or e})" if what == "aside" else f"{path} is new and still in the clone ({e.strerror or e})")
    return stuck
