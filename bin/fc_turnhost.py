"""One turn of an implementer on another Mac, reached over ssh. This side sends the task's files, gets back the ones the turn changed, and keeps the
rest: the tests, the commits, the board and the cost. `compose hostrun turn` (fc_hostrun) is the other side.

What goes: the files git knows, the files the read guard lets the model read, the guard itself, the prompt, the model id with its effort and time limit,
and the workspace's name. Never a key, a token or an environment: the programs, the sign-ins and the keys are that machine's own.
What comes back is one line: how the turn ended, what it cost, and the clone's files it created, changed or deleted. They are checked whole before the
first one is touched. The standard input of the turn's ssh stays open for as long as this side waits, and that side ends the turn once it closes."""
import base64, hashlib, io, json, os, re, shlex, shutil, subprocess, tarfile, tempfile, threading, uuid
from pathlib import Path
import fc_claude, fc_config, fc_core, fc_harness, fc_models, fc_proc, fc_providers, fc_readguard, fc_vhost

ANSWER = "compose-hostrun-answer "  # starts the one line that is an answer: a login shell may print a greeting, and an older compose its usage
BEAT, SILENCE = 5, 30  # seconds between two signs of life sent to the host, and without one until it takes the connection for dead
SEND_LIMIT = 1800  # seconds the copy may take
LONGEST = 900  # seconds: Claude Code's turn has this limit of its own, whatever the task's is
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


def pack(wt, request, allow, into):
    """Write the archive the host unpacks to the file `into`: `request.json`, the clone's files under `clone/`, and those of `allow` outside it under
    `beside/` with their whole path. Returns the names of the clone's files."""
    root = Path(wt).resolve()
    there = [Path(f) for f in allow if Path(f).is_file()]
    names = {*fc_vhost.tracked(root), *(str(f.relative_to(root)) for f in there if root in f.parents)}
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
        place(wt, out["files"], out["gone"], names)
        if guard and out["refused"]:
            with open(guard["log"], "a") as f:  # the run counts the guard's refusals here
                f.writelines(" ".join(line.splitlines()) + "\n" for line in out["refused"])
        ended, text = out["ended"], fc_core.scrub(out["text"])
        if ended == "ok":
            return out["session"], text, out["tools"], usage
    except (KeyError, TypeError, ValueError, AttributeError, OSError, EOFError, tarfile.TarError) as e:
        raise RuntimeError(f"the turn on {host} gave an answer this compose cannot use: {type(e).__name__}: {e}")
    if ended == "RateLimited":
        raise fc_models.RateLimited(usage, text)
    if ended == "PaymentRequired":
        raise fc_models.PaymentRequired(str(out.get("provider")), f"{text} (the account {host} uses)")
    if ended == "TimeoutExpired":
        raise subprocess.TimeoutExpired(f"the turn on {host}", timeout or LONGEST)
    raise RuntimeError(f"{host}: {text}")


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


def _why_not(root, member, name, others, gone, sent):
    """Why the entry `name` that came back may not touch the clone `root`, or None. `member` is its tar entry, None for a deletion."""
    parts = name.split("/")
    if "\0" in name or any(p in ("", ".", "..") for p in parts):
        return "is no path inside the clone"
    if any(map(_private, parts)):
        return "is git's or compose's own"
    path, above = root / name, ["/".join(parts[:i]) for i in range(1, len(parts))]
    if any((root / a).is_symlink() or member is not None and a.casefold() in others for a in above):  # what is deleted goes first
        return "leads through a link or a file"
    if member is None:
        return None if name in sent and not (path.is_dir() and not path.is_symlink()) else "was never sent"
    if any((root / a).is_file() and a not in gone for a in above):
        return "leads through a file"
    if path.is_dir() and not path.is_symlink() and any(str(Path(d, f).relative_to(root)) not in gone for d, dirs, files in os.walk(path)
                                                       for f in [*files, *(x for x in dirs if os.path.islink(os.path.join(d, x)))]):
        return "is a folder that holds other files"
    if member.issym():
        steps = member.linkname.split("/")
        up = next((i for i, s in enumerate(steps) if s != ".."), len(steps))  # a `..` after a name may follow another link up, so only leading ones count
        real = Path(os.path.realpath(path.parent / member.linkname))
        if member.linkname.startswith("/") or up > len(above) or ".." in steps[up:] or any(map(_private, steps)) or not (real == root or root in real.parents):
            return "is a link that leaves the clone"
    elif not member.isreg():
        return "is neither a file nor a link"
    return None


def place(wt, files, gone, sent):
    """Put what a turn changed into the clone `wt`: the base64 tar `files`, and the names `gone` it deleted, each of which must be in `sent`. Everything is
    checked, then written beside the clone, and only then moved in. One entry that may not be there refuses the whole with a RuntimeError."""
    root, gone = Path(wt).resolve(), set(gone)
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(files)), mode="r:gz") as tar:
        got = [(m, tar.extractfile(m).read() if m.isreg() else None) for m in tar.getmembers()]
    others = {m.name.casefold() for m, _ in got}
    bad = "one file came back twice" if len(others) != len(got) else next(
        (f"{name} {why}" for m, name in [*((m, m.name) for m, _ in got), *((None, n) for n in sorted(gone))] if (why := _why_not(root, m, name, others, gone, sent))), None)
    if bad:
        raise RuntimeError(f"nothing the turn changed was taken over: {bad}")
    fresh = Path(tempfile.mkdtemp(prefix=f"{root.name}.back-", dir=root.parent))  # the clone's own disk, so each file moves in whole
    try:
        for i, (m, data) in enumerate(got):
            if data is None:
                (fresh / str(i)).symlink_to(m.linkname)
            else:
                with open(fresh / str(i), "wb", opener=lambda f, flags: os.open(f, flags, 0o777 if m.mode & 0o100 else 0o666)) as f:  # less this Mac's umask, as git does
                    f.write(data)
        for name in gone:
            (root / name).unlink(missing_ok=True)
        for i, (m, _) in enumerate(got):
            path = root / m.name
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)  # only empty folders are left in it
            path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(fresh / str(i), path)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
