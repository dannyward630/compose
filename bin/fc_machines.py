"""`compose fleet --machines`: how this Mac, the hosts the config names and the machines managers build on are doing, for a panel that polls it.

This Mac comes with what compose decides about it: the load marks, whether it holds new work now, the sessions the shed keeps paused, and
the busiest program compose did not start. The others are read over ssh, with one short limit, and never when
Tailscale says they are offline; compose keeps no guard there, so those fields are null. Every step has a limit and trouble on one machine,
this one included, costs only what could not be read. Writes no file and moves no hold (fc_load.look).
`chosen` is for `compose manager`: which of these machines a name means, and whether it can build."""
import contextlib, ipaddress, json, os, re, subprocess
from concurrent.futures import ThreadPoolExecutor
import fc_accounts, fc_browser, fc_choice, fc_config, fc_load, fc_models, fc_shed, fc_started, fc_turnhost, fc_vhost, fc_where

LIMIT = 6  # seconds for one machine's answer, the kill included
QUICK = 2  # seconds for a command that only looks at this Mac: one `ps`, one `ssh -G`
SCRIPT = ("/usr/sbin/sysctl -n hw.ncpu hw.memsize vm.loadavg kern.memorystatus_vm_pressure_level; "
          "/usr/sbin/ioreg -p IODeviceTree -r -n product -d1; /usr/bin/vm_stat")
USED = (("Anonymous pages", 1), ("Pages purgeable", -1), ("Pages wired down", 1), ("Pages occupied by compressor", 1))  # Activity Monitor's sum


def facts(text):
    """{"model", "cores", "load", "memory"} from what SCRIPT printed, None for what is missing. sysctl -n leaves out the line of a value it
    does not have, so each number is known by its form and its neighbour, never by its line number."""
    def find(pattern, kind=str):
        m = re.search(pattern, text, re.M)
        return kind(m[1]) if m else None
    total = find(r"^(\d{9,})$", int)
    pages = [find(rf"^{name}:\s+(\d+)\.", int) for name, _ in USED]
    size = find(r"page size of (\d+) bytes", int)
    memory = None
    if None not in (total, size, *pages):
        used = size * sum(n * sign for n, (_, sign) in zip(pages, USED))
        memory = {"used_gb": round(used / 2**30, 1), "total_gb": round(total / 2**30, 1), "level": find(r"^(?:\d{9,}|\{.*\})\n([124])$", int)}
    load = find(r"^\{ ([\d.,]+) ", lambda n: float(n.replace(",", ".")))  # some languages write 4,12
    return {"model": find(r'"product-name" = <"(.+?)(?: \(.*)?">'), "cores": find(r"^(\d{1,4})\n(?:\d{9,}$|\{)", int),
            "load": None if load is None else round(load, 1), "memory": memory}


def program(path):
    """What a person calls the program at `path`: the outermost app it is part of, else its file name."""
    app = re.search(r"([^/]+)\.app/", path)
    return app[1] if app else os.path.basename(path)


def ask(argv, limit=LIMIT):
    """Run `argv` for at most `limit` seconds. Not fc_proc.run_limited, which gives a command up to 5 s more to end and then waits for whatever
    still holds its output: here the kill is at once."""
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=limit)


def read(argv):
    """The facts of the Mac `argv` runs SCRIPT on, or None when it gave no answer, whatever the reason."""
    try:
        p = ask(argv)
        return facts(p.stdout) if p.returncode == 0 else None
    except Exception:  # one machine's trouble is never another's
        return None


def busiest(memory):
    """The program compose did not start that uses the most CPU, or the most memory when `memory` holds; None when there is none or
    it cannot be read."""
    try:
        rows = fc_shed.table(timeout=QUICK)
        ours = {p for pid in [os.getpid(), *(e["pid"] for e in fc_started.entries())] for p in fc_shed.tree(pid, rows)}
        row = fc_shed.largest(ours, timeout=QUICK) if memory else fc_shed.hottest(rows, ours)
        path = ask(["ps", "-o", "comm=", "-p", str(row[0])], QUICK).stdout.strip() if row else ""
    except Exception:  # a slow `ps`, or one that prints what fc_shed cannot read
        return None
    if not path:  # none, or it ended meanwhile
        return None
    return {"name": program(path), "cores": None if memory else round(row[2] / 100, 1), "gb": round(row[1], 1) if memory else None}


def guard(avg):
    """What the load guard decides now at the load `avg`, None when load.json or shed.json cannot be read. shed.json is read here because
    fc_shed.state() takes a damaged one for nothing paused."""
    try:
        look, shed = fc_load.look(avg), fc_shed.home() / "shed.json"
        paused = json.loads(shed.read_text())["paused"] if shed.exists() else []
        return {"state": "held" if look["held"] else "warned" if look["warn"] else "free", "why": look["why"],
                "paused": sum(fc_shed.alive(e["pid"]) for e in paused)}
    except Exception:
        return None


def this_mac():
    got, avg, level = read(["sh", "-c", SCRIPT]) or facts(""), os.getloadavg()[0], fc_load.memory_level()
    marks = fc_load.limits()
    del marks["cores"]
    if got["memory"]:
        got["memory"]["level"] = level  # the level the guard judged
    return {"id": "here", "here": True, "name": got["model"] or "This Mac", "state": "online", "last_seen": None, "uses": [], **got,
            "load": round(avg, 1), "marks": marks, "guard": guard(avg), "busiest": busiest((level or 0) >= 2)}


def tailnet_entry(host, status):
    """The entry of Tailscale's `status` that `host` (a name, a full DNS name, a .local name or an address, with or without user@) means,
    this Mac's included, or None. A short name, the first label of a .local one too, is a machine of this Mac's own tailnet before one shared from another."""
    name = host.rsplit("@", 1)[-1].lower().rstrip(".")
    if name.endswith(".local"):
        name = name.split(".")[0]
    me = status.get("Self") or {}
    dns = lambda e: (e.get("DNSName") or "").lower().rstrip(".")
    entries = sorted([me, *(status.get("Peer") or {}).values()], key=lambda e: dns(e).partition(".")[2] != dns(me).partition(".")[2])
    try:
        address = str(ipaddress.ip_address(name))
    except ValueError:
        return next((e for e in entries if dns(e) and name == (dns(e) if "." in name else dns(e).split(".")[0])), None)
    return next((e for e in entries if address in (e.get("TailscaleIPs") or [])), None)


def machine_of(host, status):
    """The entry of Tailscale's `status` that `host` means, by its own name or else by the one ~/.ssh/config gives it, or None. `ssh -G`
    prints the settings of a login and connects to nothing; without an answer from Tailscale there is nothing to match, so it is not asked."""
    entry = tailnet_entry(host, status)
    if entry is None and status:
        try:
            found = re.search(r"^hostname (\S+)$", ask([fc_vhost.ssh_argv(host, "")[0], "-G", host], QUICK).stdout, re.M)
            entry = tailnet_entry(found[1], status) if found else None
        except (OSError, ValueError, subprocess.SubprocessError):  # still unknown, so it is tried
            pass
    return entry


def hosts(names=()):
    """[(host as the config or a manager names it, its id, what compose sends there, its Tailscale entry or None)], each machine once and never this Mac. The id is
    the one a manager's record holds, so that it stays when the config changes, else the host without its user. `names` are looked up too: each is in a tuple of its own beside what is sent."""
    named = []
    with contextlib.suppress(SystemExit):  # a name ssh would misread: `compose status` tells it, and it is never contacted
        where = fc_where.resolve()
        named += [(host, None, use) for host, use in ((where.browser_host, "browser"), (where.verify_host, "verify")) if host]
    with contextlib.suppress(ValueError):  # a damaged record: every command of a manager tells it
        named += dict.fromkeys((h, i, "build") for record in fc_choice.managers().values() for h, i in fc_choice.named(record).items() if h != "here")
    named += [(n, None, (n,)) for n in names]
    if not named:
        return []
    status, found = fc_browser.tailscale_status(), {}
    with ThreadPoolExecutor() as pool:
        entries = list(pool.map(lambda n: machine_of(n[0], status), named))
    for (host, known, use), entry in zip(named, entries):
        if entry is None or entry is not status.get("Self"):
            machine = found.setdefault(id(entry) if entry else host.rsplit("@", 1)[-1], {"host": host, "id": None, "uses": [], "entry": entry})
            machine["id"] = machine["id"] or known
            if use not in machine["uses"]:  # two managers may name one machine in two ways
                machine["uses"].append(use)
    return [(m["host"], m["id"] or m["host"].rsplit("@", 1)[-1], m["uses"], m["entry"]) for m in found.values()]


def chosen(names, accounts):
    """{host: id} of the machines a person names for a manager, each once, `here` for this Mac. A name without a user becomes the host the config, or else a manager,
    names that machine by, since the app offers machines by their ids. Raises ValueError saying why when one cannot build with the models this config gives
    implementers, those of a program in `accounts` left out: that work stays on this Mac."""
    if set(names) == {"here"}:
        return {"here": "here"}
    fc_config.apply_config(move=False)
    known = hosts([n for n in names if n != "here"])
    out = {}
    for n in names:
        host, name = next(((n if "@" in n else host, name) for host, name, uses, _ in known if (n,) in uses), ("here", "here"))  # in none: another name of this Mac
        if name not in out.values():
            out[host] = name
    models = sorted({m for m in (fc_config.DEFAULT_MODEL, fc_models.fallback_for(fc_config.DEFAULT_MODEL)) if m and fc_accounts.program_of(m) not in accounts})
    others = [h for h in out if h != "here"] if models else []
    with ThreadPoolExecutor() as pool:
        if why := [w for w in pool.map(lambda h: fc_turnhost.problem(h, models, fc_config.WORKSPACE), others) if w]:
            raise ValueError(" ".join(why))
    return out


def other(machine):
    host, name, uses, entry = machine
    offline = entry is not None and not entry.get("Online")
    got = None if offline else read(fc_vhost.ssh_argv(host, SCRIPT))
    return {"id": name, "here": False, "name": name, "state": "offline" if offline else "online" if got else "silent",
            "last_seen": fc_browser.last_seen(entry) if offline else None, "uses": uses, **(got or facts("")), "marks": None, "guard": None, "busiest": None}


def machines():
    with ThreadPoolExecutor() as pool:  # all at once, this Mac too: the slowest one is what the command takes
        here, others = pool.submit(this_mac), pool.map(other, hosts())
        return {"machines": [here.result(), *others]}
