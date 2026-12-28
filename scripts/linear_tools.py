"""python3 scripts/linear_tools.py <file>: sign in to Linear in the browser once, write the list of tools of its server for agents to
<file> as JSON, and end the sign-in again. Once somebody signed in, the file is written whatever fails, and says what failed. It calls no
tool. The token is held in memory only, and nothing of the real ~/.compose is read: compose's modules are imported in `main`, once a
throwaway home stands in for it."""
import json, os, re, shutil, signal, string, sys, tempfile, time
from pathlib import Path

ALLOWED = ("initialize", "notifications/initialized", "tools/list")
NEWEST = "2026-07-28"  # the form without a handshake
KEYS = ("name", "title", "description", "inputSchema", "outputSchema", "annotations")
WHOLE = ("no cursor", "a null cursor")  # how a list ends that nothing is missing from
SECONDS = 90  # for everything between the sign-in and its end
PIECE = 24  # characters of a secret that are looked for on their own
LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)  # str.lower may change the length
BY_HAND = "end it by hand in Linear's settings, under Security & access, at the authorized applications"
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)


def stop(*_):
    ignore()
    raise KeyboardInterrupt

def ignore():
    """From here on nothing cuts the cleaning up short; each step of it has a time limit of its own."""
    for s in SIGNALS:
        signal.signal(s, signal.SIG_IGN)

def reader(authorization, secrets):
    """Linear's server for agents, which is sent the ALLOWED methods only. `notes` has one entry for each request, `limits` the headers about
    limits; the session's id goes to `secrets`."""
    import fc_linearmcp, fc_signin, fc_signlinear

    class Reader(fc_linearmcp.Server):
        def __init__(self):
            super().__init__(fc_signlinear.MCP, authorization)
            self.notes, self.limits, self.until = [], {}, time.monotonic() + SECONDS

        def exchange(self, method, params, headers, id=None):
            if method not in ALLOWED:
                raise ValueError("this script sends no such method")
            note, start, answer, self.came = {"method": method}, time.monotonic(), None, {}
            self.notes.append(note)
            try:
                out = super().exchange(method, params, headers, id)
                answer = out[2]
                return out
            finally:
                note["milliseconds"] = round((time.monotonic() - start) * 1000)
                self.look(note, answer)

        def look(self, note, answer):
            """Put in `note` what came of a request, also when its answer was lost."""
            came = self.came.get("headers") or {}
            secrets.add(came.get("Mcp-Session-Id"))
            note.update(status=self.came.get("status"), content_type=came.get_content_type() if came.get("Content-Type") else None,
                        content_encoding=fc_signin.plain(came.get("Content-Encoding")) or None)
            self.limits.update({n.lower(): fc_signin.plain(v) for n, v in came.items() if re.search("(^|[-_])rate|limit", n, re.I)})
            word = re.search(r'\berror="?([a-z_]{1,40})\b', came.get("WWW-Authenticate") or "")
            data = ((answer or {}).get("error") or {}) if isinstance(answer, dict) else {}
            data = data.get("data") if isinstance(data, dict) else None
            versions = [v for of in data.values() if isinstance(of, list) for v in of if isinstance(v, str) and re.fullmatch(r"[\d-]{10}", v)] if isinstance(data, dict) else []
            note.update({k: v for k, v in (("retry_after", fc_signin.plain(came.get("Retry-After"))), ("cf_mitigated", came.get("cf-mitigated") is not None),
                                           ("auth_error", word and word[1]), ("supported_versions", versions)) if v})

        def fault(self, e):
            """What the file says of the step that `e` ended."""
            note = self.notes[-1] if self.notes else {}
            reason = "stopped" if isinstance(e, KeyboardInterrupt) else getattr(e, "reason", type(e).__name__)
            return {**{k: note.get(k) for k in ("method", "status")}, "code": getattr(e, "code", None), **{k: note.get(k) for k in ("content_type", "content_encoding")},
                    "reason": reason, **({"version": fc_signin.plain(self.said.get("protocolVersion"))} if reason == "unknown version" else {})}
    return Reader()

def read(server, out):
    """Fill `out`, what the file says, as far as the server answers: with the older form, then one try of the newest, which gives the list when the older did not."""
    import fc_linearmcp, fc_signin
    about, dropped = out["server"], set()

    def take(page, form):
        out["form"] = form
        out["tools"] += [{k: t[k] for k in KEYS if k in t} for t in page["tools"]]
        dropped.update(k for t in page["tools"] for k in t if k not in KEYS)
        about.update(dropped_tool_keys=sorted(dropped), list_end=server.end)

    def ended():
        """Whether the list is whole, once its last page was taken."""
        if server.end not in WHOLE:
            raise fc_linearmcp.Trouble("", server.end)
        out["complete"] = True

    try:
        try:
            server.start()
            for page in server.pages():
                take(page, server.said["protocolVersion"])
            ended()
        finally:
            said = server.said
            info, able = (said.get(k) if isinstance(said.get(k), dict) else {} for k in ("serverInfo", "capabilities"))
            about.update(protocol=fc_signin.plain(said.get("protocolVersion")), name=fc_signin.plain(info.get("name")), version=fc_signin.plain(info.get("version")),
                         capabilities=sorted(able), session="Mcp-Session-Id" in server.agreed, instructions_length=len(str(said.get("instructions") or "")))
            server.close()
    except Exception as e:  # noqa: BLE001  the file says it
        out["failed"] = server.fault(e)

    newest = about["newest"] = {"taken": False}
    older = out["form"]
    meta = {"protocolVersion": NEWEST, "clientInfo": fc_linearmcp.CLIENT, "clientCapabilities": {}}
    try:
        for page in server.pages({"_meta": {"io.modelcontextprotocol/" + k: v for k, v in meta.items()}}, {"MCP-Protocol-Version": NEWEST, "Mcp-Method": "tools/list"}):
            if not newest["taken"]:  # resultType is what only a server of that form answers with
                newest.update(taken=True, status=server.notes[-1]["status"], code=None, resultType=page.get("resultType") == "complete",
                              ttlMs=page.get("ttlMs") if isinstance(page.get("ttlMs"), (int, float)) else None, cacheScope=fc_signin.plain(page.get("cacheScope")))
            if older:
                break
            take(page, NEWEST)
        else:
            ended()
    except Exception as e:  # noqa: BLE001
        newest.update({"failed": server.fault(e)} if newest["taken"] else server.fault(e))

def revoke(record):
    """{kind of token: the status Linear answered its end with}, 5 seconds each."""
    import fc_signin
    return {kind: fc_signin.request(record["revocation_endpoint"], form={"token": record[kind], "token_type_hint": kind + "_token", "client_id": record["client_id"]}, seconds=5)[0]
            for kind in ("refresh", "access") if record.get(kind) and record.get("revocation_endpoint")}

def signed_in(home, records, secrets, seen):
    """Sign in in the browser: the record goes to `records`, every value that must not be shown to `secrets`, and to `seen` whether the code
    was `used`, the `scope` granted, and the statuses when fc_signlinear itself `revoked` the sign-in."""
    import fc_signin, fc_signlinear
    sign_in, open_page, ask = ours = fc_signin.sign_in, fc_signin.open_page, fc_signin.request

    def watched(service, address, finish):
        def noted(code, verifier, *rest):
            secrets.update((code, verifier))
            return finish(code, verifier, *rest)
        return sign_in(service, address, noted)

    def opened(url):  # a browser that `open` starts gets this environment: with the throwaway home it would start as a new one
        away = {k: os.environ.pop(k) for k in ("HOME", "COMPOSE_CONFIG")}
        os.environ.update({"HOME": home} if home else {})
        try:
            open_page(url)
        finally:
            os.environ.update(away)

    def request(url, form=None, **kw):
        exchange = form is not None and "code" in form
        seen["used"] = seen["used"] or exchange
        status, out = ask(url, form=form, **kw)
        if exchange:
            seen["scope"] = fc_signin.plain(out.get("scope"))
        elif form is not None and "token_type_hint" in form:
            seen["revoked"][form["token_type_hint"]] = status
        return status, out

    def keep(record):
        secrets.update(record.get(k) for k in ("access", "refresh", "client_id"))
        records.append(record)

    fc_signin.sign_in, fc_signin.open_page, fc_signin.request = watched, opened, request
    try:
        fc_signlinear.sign_in("linear-tools", keep)
    finally:
        fc_signin.sign_in, fc_signin.open_page, fc_signin.request = ours

def removed(text, secrets):
    """(the JSON `text` with what was found of `secrets` as <removed>, how many places that were). Looked for: each value of 8 characters and more,
    in either case, and of a long one every piece of PIECE characters and more. A value that is written in another way is not found."""
    pieces = {s[i:i + PIECE] for s in (s.translate(LOWER) for s in secrets if s and len(s) >= 8) for i in range(max(1, len(s) - PIECE + 1))}
    count = 0

    def clean(literal):
        nonlocal count
        value = json.loads(literal[0])
        low, spans = value.translate(LOWER), []
        for piece in pieces:
            at = low.find(piece)
            while at >= 0:
                spans.append((at, at + len(piece)))
                at = low.find(piece, at + 1)
        if not spans:
            return literal[0]
        out, end = "", 0
        for a, b in sorted(spans):
            if a >= end:
                out += value[end:a] + "<removed>"
                count += 1
            end = max(end, b)
        return json.dumps(out + value[end:])
    return re.sub(r'"(?:[^"\\]|\\.)*"', clean, text), count

def write(target, text):
    """`target` as a whole or not at all, for its owner only."""
    fd, temp = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(temp, target)
    except BaseException:
        os.unlink(temp)
        raise

def ended_line(statuses):
    """What to say of a sign-in whose end was answered with `statuses`: nothing when Linear confirmed it."""
    return "" if statuses and set(statuses.values()) == {200} else f"Linear did not confirm that this sign-in has ended: {BY_HAND}."

def work(target, home):
    """Sign in, read, revoke, and only then write; whether the list is whole."""
    import fc_signin
    records, secrets, server = [], set(), None
    seen = {"used": False, "scope": "", "revoked": {}}
    out = {"complete": False, "form": None, "failed": None, "tools": [], "server": {}}
    print("Your browser will open to sign in to Linear. Linear will ask for reading and writing; allow both. "
          "This only reads the names and descriptions of Linear's tools, and signs out again.", flush=True)
    try:
        try:
            signed_in(home, records, secrets, seen)
            server = reader("Bearer " + records[0]["access"], secrets)
            read(server, out)
        finally:
            try:
                ignore()
            finally:  # also when a signal came just before it
                if records:
                    seen["revoked"] = revoke(records[0])
    except (KeyboardInterrupt, Exception) as e:  # noqa: BLE001  a traceback could show a value
        stopped = isinstance(e, KeyboardInterrupt)
        if not records:
            unsure = f" If you had already allowed Compose in the browser, {BY_HAND}." if stopped else \
                " " + ended_line(seen["revoked"]) if seen["used"] else ""
            sys.exit(("Stopped, so no file was written." if stopped else str(e) if isinstance(e, fc_signin.NotConnected)
                      else f"This did not work ({type(e).__name__}), so no file was written.") + unsure.rstrip())
        out["failed"] = out["failed"] or (server.fault(e) if server else {"method": None, "reason": "stopped" if stopped else type(e).__name__})
    out["server"].update(scope=seen["scope"], revocation=seen["revoked"], limit_headers=server.limits if server else {}, requests=server.notes if server else [])
    text, count = removed(json.dumps(out, indent=2) + "\n", secrets)
    failed = not out["complete"] and out["server"].get("newest", {}).get("failed") or out["failed"]
    how = failed and f"{failed['method'] or 'the start'} failed ({failed['reason']}" + (f", HTTP status {failed['status']})" if failed.get("status") else ")")
    said = "" if not failed else f" The list is whole, but {how}." if out["complete"] else f" The list is not complete: {how}."
    said += f" {count} parts of the sign-in in it were replaced by <removed>." if count else ""
    unsure = ended_line(seen["revoked"])
    said += "\n" + unsure if unsure else ""
    try:  # before anything is printed: the terminal may be gone
        write(target, text)
    except OSError:
        print(text, flush=True)
        sys.exit(f"{target} could not be written, so what it would hold is printed above.{said}")
    print(f"Wrote {len(out['tools'])} tools to {target}.{said}")
    print("Look through the file before you share it: descriptions can name teams or people.")
    return out["complete"]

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
        for name in [n for n in os.environ if re.search("KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH|CONFIG_CONTENT", n, re.I)]:
            del os.environ[name]
        os.environ.update(HOME=temp, COMPOSE_CONFIG=str(Path(temp, ".compose", "config.json")))
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
        whole = work(target, home)
    except KeyboardInterrupt:
        sys.exit("Stopped, so no file was written.")
    except Exception as e:  # noqa: BLE001  a traceback could show a value
        sys.exit(f"This did not work ({type(e).__name__}), so no file was written.")
    finally:
        try:
            ignore()
        finally:
            if temp:
                shutil.rmtree(temp, ignore_errors=True)
    if not whole:
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
