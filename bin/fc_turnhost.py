"""One turn of an implementer on another Mac, reached over ssh. This side sends the task's files, gets back the ones the turn changed, and keeps the
rest: the tests, the commits, the board and the cost. `compose hostrun turn` (fc_hostrun) is the other side.

What goes: the files git knows, the files the read guard lets the model read, the guard itself, the prompt, the model id with its effort and time limit,
and the workspace's name. Never a key, a token or an environment: the programs, the sign-ins and the keys are that machine's own.
What comes back is one line: how the turn ended, what it cost, and the clone's files it created, changed or deleted. They are checked whole before the
first one is touched. The standard input of the turn's ssh stays open for as long as this side waits, and that side ends the turn once it closes."""
import base64, hashlib, io, json, os, re, shlex, shutil, subprocess, tarfile, tempfile, threading, unicodedata, uuid
from pathlib import Path
import fc_claude, fc_config, fc_core, fc_harness, fc_models, fc_proc, fc_providers, fc_readguard, fc_vhost

ANSWER = "compose-hostrun-answer "  # starts the one line that is an answer: a login shell may print a greeting, and an older compose its usage
BEAT, SILENCE = 5, 30  # seconds between two signs of life sent to the host, and without one until it takes the connection for dead
SEND_LIMIT = 1800  # seconds the copy may take
LONGEST = 900  # seconds: Claude Code's turn has this limit of its own, whatever the task's is
OPENCODE = ("opencode.json", "opencode.jsonc")  # the person's own, which a run copies into the clone (fc_implement.run_task), may hold a key
SPARE = 600  # seconds past the turn's own limit, which the host keeps, before this side gives up on the answer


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
    RuntimeError, and the same edits in the clone, whichever way it ended. When the connection dies it is a RuntimeError and the clone is as it was.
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
        raise RuntimeError(f"copying the task to {host} failed: {said(p)}")
    p = held_open(fc_vhost.ssh_argv(host, fc_vhost.login(f'exec compose hostrun turn "{sent_to}/request.json"')), max(timeout or 0, LONGEST) + SPARE)
    out = answered(p.stdout)
    if out is None:
        raise RuntimeError(f"the turn on {host} ended without an answer: {said(p)}")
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
