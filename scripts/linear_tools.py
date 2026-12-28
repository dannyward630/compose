"""python3 scripts/linear_tools.py <file>: sign in to Linear in the browser once, write the list of tools of its server for agents to
<file> as JSON, and end the sign-in again. It calls no tool. The token is held in memory only, and nothing of the real ~/.compose is
read: compose's modules are imported in `main`, once a throwaway home stands in for it."""
import json, os, re, shutil, signal, sys, tempfile, time
from pathlib import Path

ALLOWED = ("initialize", "notifications/initialized", "tools/list")
NEWEST = "2026-07-28"  # the form without a handshake
KEYS = ("name", "title", "description", "inputSchema", "outputSchema", "annotations")
BY_HAND = "end it by hand in Linear's settings, under Security & access, at the authorized applications"
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def stop(*_):
    ignore()
    raise KeyboardInterrupt

def ignore():
    """From here on nothing cuts the cleaning up short; each step of it has a time limit of its own."""
    for s in SIGNALS:
        signal.signal(s, signal.SIG_IGN)

def reader(authorization):
    """Linear's server for agents, which is sent the ALLOWED methods only; `notes` has one entry for each, `limits` the names of the headers about limits."""
    import fc_linearmcp, fc_signlinear

    class Reader(fc_linearmcp.Server):
        def __init__(self):
            super().__init__(fc_signlinear.MCP, authorization)
            self.notes, self.limits = [], set()

        def exchange(self, method, params, headers, id=None):
            if method not in ALLOWED:
                raise ValueError("this script sends no such method")
            note, start = {"method": method}, time.monotonic()
            self.notes.append(note)
            try:
                status, came, answer = super().exchange(method, params, headers, id)
            finally:
                note["milliseconds"] = round((time.monotonic() - start) * 1000)
            note.update(status=status, content_type=came.get_content_type() if came.get("Content-Type") else None)
            self.limits.update(n.lower() for n in came if re.search("rate|limit", n, re.I))
            return status, came, answer

        def newest(self):
            """Whether tools/list is taken without a handshake. `resultType` is what only a server of that form answers with."""
            meta = {"protocolVersion": NEWEST, "clientInfo": fc_linearmcp.CLIENT, "clientCapabilities": {}}
            try:
                page = self.request("tools/list", {"_meta": {"io.modelcontextprotocol/" + k: v for k, v in meta.items()}},
                                    {"MCP-Protocol-Version": NEWEST, "Mcp-Method": "tools/list"})
            except fc_linearmcp.Trouble as e:
                return {"taken": False, "status": e.status, "code": e.code}
            return {"taken": isinstance(page.get("tools"), list), "status": self.notes[-1]["status"], "code": None, "resultType": page.get("resultType") == "complete"}
    return Reader()

def read(server, secrets):
    """What the file says. The session's id goes to `secrets`."""
    import fc_linearmcp, fc_signin
    try:
        try:
            said = server.start()
            session = server.agreed.get("Mcp-Session-Id")
            secrets.add(session)
            tools = server.tools()
        finally:
            server.close()
    except fc_linearmcp.Trouble as e:  # a server of the newest form alone refuses the handshake: the one thing to know then
        raise fc_linearmcp.Trouble(f"{e}; the newest form, without a handshake, was {'taken' if server.newest()['taken'] else 'not taken'}") from None
    newest = server.newest()
    info = said.get("serverInfo") if isinstance(said.get("serverInfo"), dict) else {}
    return {"tools": [{k: t[k] for k in KEYS if k in t} for t in tools],
            "server": {"protocol": said["protocolVersion"], "name": fc_signin.plain(info.get("name")), "version": fc_signin.plain(info.get("version")),
                       "session": bool(session), "instructions_length": len(str(said.get("instructions") or "")), "limit_headers": sorted(server.limits),
                       "newest": newest, "requests": server.notes}}

def revoke(record):
    """Whether Linear confirmed the end of both tokens, 5 seconds each."""
    import fc_signin
    ended = [fc_signin.request(record["revocation_endpoint"], form={"token": record[kind], "token_type_hint": kind + "_token", "client_id": record["client_id"]}, seconds=5)[0] == 200
             for kind in ("refresh", "access") if record.get(kind) and record.get("revocation_endpoint")]
    return bool(ended) and all(ended)

def signed_in(home, records, secrets):
    """Sign in in the browser: the record goes to `records`, and every value that must not be shown to `secrets`."""
    import fc_signin, fc_signlinear
    sign_in, open_page = fc_signin.sign_in, fc_signin.open_page

    def watched(service, address, finish):
        def noted(code, verifier, *rest):
            secrets.update((code, verifier))
            return finish(code, verifier, *rest)
        return sign_in(service, address, noted)

    def opened(url):  # a browser that `open` starts gets this environment: with the throwaway home it would start as a new one
        ours = {k: os.environ.pop(k) for k in ("HOME", "COMPOSE_CONFIG")}
        os.environ.update({"HOME": home} if home else {})
        try:
            open_page(url)
        finally:
            os.environ.update(ours)

    fc_signin.sign_in, fc_signin.open_page = watched, opened
    try:
        fc_signlinear.sign_in("linear-tools", records.append)
    finally:
        fc_signin.sign_in, fc_signin.open_page = sign_in, open_page
    secrets.update(records[0].get(k) for k in ("access", "refresh", "client_id"))

def work(target, home):
    """Sign in, read, revoke, and only then write; the line to print."""
    import fc_core, fc_signin, fc_linearmcp
    records, secrets = [], set()
    print("Your browser will open to sign in to Linear. This only reads the names and descriptions of Linear's tools, and signs out again.", flush=True)
    try:
        try:
            signed_in(home, records, secrets)
            out = read(reader("Bearer " + records[0]["access"]), secrets)
        finally:
            ignore()
            if records and not revoke(records[0]):
                print(f"Linear did not confirm that this sign-in has ended: {BY_HAND}.", flush=True)
    except KeyboardInterrupt:
        sys.exit("Stopped, so no file was written." + ("" if records else f" If you had already allowed Compose in the browser, {BY_HAND}."))
    except fc_signin.NotConnected as e:
        sys.exit(str(e))
    except fc_linearmcp.Trouble as e:
        sys.exit(f"Linear {e}, so no file was written.")
    text = json.dumps(out, indent=2) + "\n"
    if any(s in text or json.dumps(s)[1:-1] in text for s in secrets if s):
        sys.exit("What Linear answered holds a part of the sign-in, so no file was written.")
    os.umask(0o077)
    fc_core.atomic_write(target, text)
    return f"Wrote {len(out['tools'])} tools to {target}"

def main(argv):
    if len(argv) != 1:
        sys.exit("Name the file to write: python3 scripts/linear_tools.py <file>")
    target = Path(argv[0]).absolute()
    try:
        with tempfile.TemporaryFile(dir=target.parent):
            pass
        if target.is_dir():
            raise IsADirectoryError
    except OSError:
        sys.exit(f"{target} cannot be written, so nothing was asked of Linear.")
    home, temp = os.environ.get("HOME"), None
    try:
        for s in SIGNALS:
            signal.signal(s, stop)
        temp = tempfile.mkdtemp(prefix="linear-tools-")
        for name in [n for n in os.environ if re.search("KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|CONFIG_CONTENT", n, re.I)]:
            del os.environ[name]
        os.environ.update(HOME=temp, COMPOSE_CONFIG=str(Path(temp, ".compose", "config.json")))
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
        print(work(target, home))
    except KeyboardInterrupt:
        sys.exit("Stopped, so no file was written.")
    except Exception as e:  # noqa: BLE001  a traceback could show a value
        sys.exit(f"This did not work ({type(e).__name__}), so no file was written.")
    finally:
        ignore()
        if temp:
            shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    main(sys.argv[1:])
