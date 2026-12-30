"""`compose hostrun`: what another machine runs for the working Mac. Run by compose over ssh, never by hand.

- `e2e <request.json>` (fc_vhost): the e2e stage of the files it was sent. Run from the copy's folder, it reads the request the working Mac wrote there,
  runs fc_e2e's stage here (this machine is the one the stage runs on, whatever its own config says), prints what the stage prints, and writes the
  records to a result file the working Mac reads back.
- `turn <request.json>` (fc_turnhost): one implementer turn on a copy of a task's files, under this machine's own workspace of the name the request
  gives, with its own programs, sign-ins and keys. The copy is ~/.compose/build/<name>, and what belongs to it lies beside it: the guard, the files
  outside the clone, the harness's sessions.
- `ready <models> --workspace <name>` (fc_turnhost): what this machine lacks to run such a turn.
The last two answer on one line of their own (fc_turnhost.ANSWER). Imports only lower modules."""
import base64, fcntl, hashlib, io, json, os, select, shutil, stat, subprocess, sys, tarfile, threading, time
from pathlib import Path
import fc_accounts, fc_config, fc_core, fc_e2e, fc_implement, fc_models, fc_pi, fc_proc, fc_providers, fc_readguard, fc_ready, fc_turnhost, fc_vhost

HERE = Path(".compose-host")  # in the copy: the request, the result, and the cases' screenshots
FREE_WAIT = 60  # seconds a turn waits for the one before it, whose connection died, to end


def cmd_hostrun(argv):
    """`e2e` exits 0 when the stage ran to its end, whether or not its cases passed (the records say), 1 when it could not run. The other two exit 0 with an answer."""
    if len(argv) == 2 and argv[0] == "e2e":
        return e2e(argv[1])
    if len(argv) == 2 and argv[0] == "turn":
        return turn(Path(argv[1]).resolve())
    if len(argv) > 3 and argv[0] == "ready" and argv[-2] == "--workspace":
        why = under(argv[-1]) or "; ".join(dict.fromkeys(filter(None, map(lacks, argv[1:-2])))) or None
        return answer({"problem": why})
    sys.exit("usage: compose hostrun e2e|turn <request.json> | ready <models> --workspace <name>: run by compose on another machine, never by hand")


def e2e(request):
    fc_config.apply_config(move=False)  # this machine's own keys and settings: the stage's models and jev run on them
    req = json.loads(Path(request).read_text())
    known = req["known"]
    known["marks"] = {int(k): v for k, v in known["marks"].items()}  # JSON keys are strings
    report, findings = {"e2e": []}, []
    fc_e2e.e2e_stage(Path.cwd(), req["cfg"], {}, report, findings, HERE.resolve(), retry=req["retry"], keep=req["keep"],
                     placed={"browser": req["browser"], "known": known})
    (HERE / "e2e-result.json").write_text(json.dumps({"records": report["e2e"]}))


def answer(out):
    print("\n" + fc_turnhost.ANSWER + json.dumps(out), flush=True)


def under(workspace):
    """Take on this machine's own settings and keys under its workspace `workspace`, for this process alone. Why it cannot, or None."""
    fc_config.PICKED = {"workspace": workspace}
    try:
        if workspace != "default" and workspace not in (fc_config.read_config().get("workspaces") or {}):
            return f"it has no workspace named {workspace}"
        fc_config.apply_config(move=False)
        return None
    except (SystemExit, OSError, ValueError, AttributeError) as e:
        return f"its compose cannot use its own settings: {fc_core.scrub(str(e))}"
    finally:
        sys.stderr = fc_core.Scrubbed(sys.stderr)


# ---------- ready ----------

def entries(path, *keys):
    """The names in the JSON object at `path`, under `keys`; none when it cannot be read. What they hold is never looked at."""
    try:
        found = json.loads(Path(path).read_text())
        for k in keys:
            found = found[k]
        return set(found) if isinstance(found, dict) else set()
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def lacks(model):
    """What this machine lacks for a turn of `model`, or None: its program, then its sign-in or key. Nothing here is paid for or starts an agent."""
    program = fc_accounts.program_of(model)
    if program:
        row = fc_accounts.ROWS[program]
        if not shutil.which(row["exe"]):
            return f"{row['name']} is not installed there"
        aside = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("ANTHROPIC_")}  # a turn of Claude Code runs without them (fc_claude.headless_env)
        try:
            signed_in = {"claude": lambda: fc_ready.claude_sign_in()[0], "codex": fc_ready.codex_signed_in, "grok": fc_ready.grok_signed_in}[program]()
        finally:
            os.environ.update(aside)
        return None if signed_in else f"{row['name']} is not signed in there" if signed_in is False else f"{row['name']} did not say whether it is signed in there"
    pi = model.startswith("pi:")
    exe, provider = ("pi" if pi else "opencode"), model.removeprefix("pi:").split("/")[0]
    if not shutil.which(exe):
        return f"{exe} is not installed there"
    if fc_config.provider_of(model):
        return None if fc_providers.reach(provider)[0] else f"its local provider {provider} does not answer"
    if provider in ("openrouter", "openrouter-fast"):
        if pi and provider in fc_pi.pi_auth_overrides(fc_pi.PI_AUTH):
            return f"pi holds a key of its own for {provider} there, which it uses instead of the workspace's"
        if pi and provider == "openrouter-fast" and provider not in entries(fc_pi.PI_MODELS, "providers"):
            return "pi does not know the provider openrouter-fast there: run `compose setup` on it"
        return None if fc_config.openrouter_key() else f"it has no OpenRouter key for the workspace {fc_config.WORKSPACE}"
    if pi and provider not in entries(fc_pi.PI_AUTH) | entries(fc_pi.PI_MODELS, "providers") and not os.environ.get(fc_config.provider_env(provider)):
        return f"pi has no sign-in or key for {provider} there"
    return None  # OpenCode keeps its sign-ins in ways of its own: a missing one fails the turn with the provider's words


# ---------- turn ----------

def end_with_the_line():
    """End this process and everything it started once the working Mac is gone: its end of the standard input closed, or nothing came from it for SILENCE seconds."""
    while select.select([0], [], [], fc_turnhost.SILENCE)[0] and os.read(0, 4096):
        pass
    fc_proc.stop()
    time.sleep(1)
    fc_proc.stop()  # a program that was just being started when the first one looked
    fc_core.remove_scratch()
    os._exit(255)  # as ssh itself does: should the working Mac still read this, the line was lost, not the turn (fc_turnhost.Lost)


def state(root):
    """{path: what it holds} of the files and links under `root`. What cannot be read raises, a `root` that is gone too: it must never pass for deleted files."""
    out = {}
    if os.path.islink(root):
        raise OSError(f"{root} is a link now")  # what it leads to is this machine's own
    for d, dirs, files in os.walk(root, onerror=fc_turnhost.unreadable):
        for p in (os.path.join(d, n) for n in dirs + files):
            mode = os.lstat(p).st_mode
            if stat.S_ISLNK(mode):
                out[os.path.relpath(p, root)] = ("link", os.readlink(p))
            elif stat.S_ISREG(mode):
                out[os.path.relpath(p, root)] = (bool(mode & 0o100), hashlib.sha256(Path(p).read_bytes()).hexdigest())
    return out


def take(lock):
    """Whether this turn has the copy to itself: the one before it may still be ending."""
    limit = time.monotonic() + FREE_WAIT
    while time.monotonic() < limit:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            time.sleep(0.2)
    return False


def made_by_tools(name):
    """Whether a new file is trail's graph, an install or a test runner's cache, which git ignores in the clone and which the clone has of its own: not the turn's work."""
    folders = name.split("/")[:-1]
    return folders[:1] == ["graft"] or folders[:1] == [".trail"] and folders[1:2] != ["learnings"] or not {"node_modules", ".venv", "__pycache__", ".pytest_cache"}.isdisjoint(folders)


def turn(request):
    watcher = threading.Thread(target=end_with_the_line, daemon=True)
    watcher.start()
    fc_proc.keep_awake()
    sent, req = request.parent, json.loads(request.read_text())
    copy = Path(os.path.realpath(sent.parent)) / req["name"]
    with open(f"{copy}.lock", "a") as lock:
        if why := under(req["workspace"]) or (None if take(lock) else "the turn before this one has not ended there"):
            out = {"ended": "RuntimeError", "text": why, "usage": None}
            before = None
        else:
            there, back = lay_out(sent, copy, req)
            before = state(copy)
            out = run(copy, req, there)
        if fc_proc.STOP.is_set():
            watcher.join()  # it ends this process, once everything the turn started is gone
        found = {"gone": [], "refused": [], "files": packed(copy, [])}
        if before is not None:
            try:
                found = changes(copy, before, back)
            except Exception as e:  # noqa: BLE001 - the turn was billed: how it ended and what it cost are told all the same
                out = {**out, "ended": "RuntimeError" if out["ended"] == "ok" else out["ended"],
                       "text": f"{'' if out['ended'] == 'ok' else out['text'] + '; '}what the turn changed could not be read there: {e}"}
            out["text"] = back(out["text"])
        files = found.pop("files")
        answer({**json.loads(fc_core.scrub(json.dumps({"session": None, "tools": 0, **out, "ledger": fc_core.LEDGER.rows, **found}))), "files": files})


def packed(copy, names):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for n in names:
            tar.add(copy / n, arcname=n, recursive=False)
    return base64.b64encode(buf.getvalue()).decode()


def changes(copy, before, back):
    """What the turn did to the copy since `before`: the files it created or changed, the names it deleted, and the calls the guard refused."""
    after, log = state(copy), Path(f"{copy}.refused")
    return {"files": packed(copy, sorted(n for n in after if before.get(n) != after[n] and (n in before or not made_by_tools(n)))), "gone": sorted(before.keys() - after.keys()),
            "refused": [back(l) for l in log.read_text().splitlines()] if log.exists() else []}


def lay_out(sent, copy, req):
    """Make the copy exactly the files that were sent, with the guard and the files outside the clone beside it. Returns two functions: a text with the
    working Mac's paths as this machine's, and the way back."""
    beside, clone = f"{copy}.beside", req["clone"]
    for old in (copy, Path(beside), *(p for p in sent.parent.glob(f"{req['name']}.*.sent") if p != sent)):  # the last: of a turn that never began
        if old.is_symlink():
            old.unlink()
        elif old.exists():
            old.chmod(0o700)
            for d, dirs, _ in os.walk(old):
                for n in dirs:  # a folder an earlier turn closed is opened, before the walk goes into it, or no turn could follow
                    if not os.path.islink(os.path.join(d, n)):
                        os.chmod(os.path.join(d, n), 0o700)
            shutil.rmtree(old)
    for part in ("clone", "beside"):
        (sent / part).mkdir(exist_ok=True)
    os.rename(sent / "clone", copy)
    os.rename(sent / "beside", beside)
    shutil.rmtree(sent)
    # a file outside the clone that was not there to send is moved too: its path must never reach a file of this machine's own
    outside = [f for f in req["allow"] or () if not any(f.startswith(c + "/") for c in clone)]
    def there(value):
        for f in outside:
            value = fc_vhost.moved(value, [f], beside + f)
        return fc_vhost.moved(value, clone, str(copy))
    Path(f"{copy}.refused").unlink(missing_ok=True)
    guard = fc_readguard.guard_file(copy)
    guard.unlink(missing_ok=True)
    if req["allow"] is not None:
        guard.write_text(json.dumps({"root": str(copy), "allow": there(req["allow"]), "installers": [], "log": f"{copy}.refused"}))
    return there, lambda text: fc_vhost.moved(fc_vhost.moved(text, [beside], ""), [copy], clone[-1])


def run(copy, req, there):
    """The turn itself, without a terminal, and how it ended."""
    os.environ["GIT_CEILING_DIRECTORIES"] = str(copy.parent)  # the copy has no .git: a home folder kept in git is not the task's repository
    fc_config.EFFORTS.pop(req["model"], None)
    if req["effort"]:
        fc_config.EFFORTS[req["model"]] = req["effort"]
    try:
        session, reply, tools, usage = fc_implement.implementer(copy, req["model"], there(req["prompt"]), req["session"], timeout=req["timeout"])
        return {"ended": "ok", "session": session, "text": reply, "tools": tools, "usage": usage}
    except fc_models.RateLimited as e:
        return {"ended": "RateLimited", "text": e.why, "usage": e.usage}
    except fc_models.PaymentRequired as e:
        return {"ended": "PaymentRequired", "provider": e.provider, "text": e.message, "usage": None}
    except subprocess.TimeoutExpired:
        return {"ended": "TimeoutExpired", "text": "", "usage": None}
    except (Exception, SystemExit) as e:  # noqa: BLE001
        return {"ended": "RuntimeError", "text": str(e)[-2000:], "usage": None}
