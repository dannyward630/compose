"""Linear by a browser sign-in: signing in and out, the Authorization value a call to Linear's server for agents sends (fc_linearmcp), and the
one place that sends a GraphQL request to Linear's ordinary API, with a pasted key. compose registers itself with Linear's own server (MCP), once for each workspace."""
import contextlib, json, os, re, signal, sys, threading, time, urllib.parse, urllib.request
from pathlib import Path
import fc_auth, fc_core, fc_signin

MCP = "https://mcp.linear.app/mcp"  # what the sign-in is for; its published metadata names every other address
LINEAR_URL = "https://api.linear.app/graphql"
RENEW_SECONDS = 60  # a token with less time left is renewed first
TOKENS = {}  # every access token this process has read -> the workspace that holds it: what tells one from a pasted key in fc_config.LINEAR_KEY
UNSAVED = {}  # workspace -> its finished sign-in while `connect` asks who it is: what `header` gives before anything is stored
door = None  # fc_linearapi.door, which it puts here: how a question is asked with a sign-in


class SignInNeeded(RuntimeError):
    """The browser sign-in has ended; the text is one sentence with the command that signs in again."""

class TurnedAway(RuntimeError):
    """Linear refused a request with a sign-in that had just been renewed. The sign-in is kept: it may be the request."""


# ---------- what is held ----------
def _know(record, workspace):
    """Keep a sign-in's tokens out of all output, before they are used."""
    fc_core.SECRET_VALUES.update(t for t in (record.get("access"), record.get("refresh")) if t)
    if record.get("access"):
        TOKENS[record["access"]] = workspace

def token(auth, workspace):
    """The pasted key or the access token `workspace` uses, else None: a sign-in that has ended is none, and never the default workspace's."""
    for holder, kinds in auth.get("oauth", {}).items():
        _know(kinds.get("linear") or {}, holder)
    how, _, value = fc_auth.held(auth, workspace, "linear") or ("key", None, None)
    return value if how == "key" else value.get("access")

def ended(path, workspace):
    """The sentence that says to sign in again when the sign-in `workspace` uses has ended, else None."""
    held = fc_auth.held(fc_auth.read_auth(path), workspace, "linear")
    return _again(held[1]) if held and held[0] == "link" and not held[2].get("access") else None

def _again(workspace):
    return f"The Linear sign-in of workspace {workspace} has ended, so sign in again: compose workspace connect {workspace} --linear"

def listed(auth, workspace):
    """What the list of workspaces says of `workspace`'s Linear."""
    held = fc_auth.held(auth, workspace, "linear")
    if not held or held[1] != workspace:
        return "linear key " + ("inherits default" if held else "not set")
    return "linear key set" if held[0] == "key" else "linear signed in" if held[2].get("access") else "linear sign-in needed"

def tools_file(path, workspace):
    """Where fc_lineartools keeps what it found out about Linear's tools with `workspace`'s sign-in."""
    return Path(path).with_name(f"linear-tools-{workspace}.json")

def forget(path, workspace):
    """Delete what a sign-in of `workspace` left on this Mac: what it found out about the tools, and the tickets it read. Call it
    after auth.json was changed. A file that cannot be deleted undoes nothing: no other sign-in uses what is in it."""
    with contextlib.suppress(OSError):
        found = tools_file(path, workspace)
        if found.exists() or Path(path).with_name("linear-issues").exists():  # else nobody ever asked through a sign-in: a pasted key loads no module of it, and its files stay
            found.unlink(missing_ok=True)
            for issue in (Path.home() / ".compose" / "linear-get").glob("*.json"):  # what `linear get` printed in the last seconds (fc_linear_cmd)
                issue.unlink(missing_ok=True)
            import fc_linearstore
            fc_linearstore.drop(Path(path), workspace)

def set_key(path, workspace, kind, value):
    """fc_auth.set_key, and what a Linear sign-in left that a pasted Linear key takes the place of is deleted."""
    fc_auth.set_key(path, workspace, kind, value)
    if kind == "linear":
        forget(path, workspace)


# ---------- calls ----------
def post(authorization, query, variables, seconds=20):
    """The open reply of one GraphQL request to Linear, raising what urlopen raises: the one place that chooses how Linear's API is reached."""
    req = urllib.request.Request(os.environ.get("LINEAR_URL") or LINEAR_URL, data=json.dumps({"query": query, "variables": variables}).encode(),
                                 headers={"Content-Type": "application/json"})
    req.add_unredirected_header("Authorization", authorization)  # a redirect gets neither the credential nor the query
    return urllib.request.urlopen(req, timeout=seconds)

def turned_away(status, out):
    """Whether Linear did not take the key, by the reply's HTTP status and its parsed body: nothing of the call ran then."""
    errors = out.get("errors") if isinstance(out, dict) else None
    return status == 401 or any(isinstance(e, dict) and (e.get("extensions") or {}).get("code") == "AUTHENTICATION_ERROR" for e in (errors if isinstance(errors, list) else ()))

def _ready(auth, holder, refused, spare):
    """The Authorization value `holder` itself holds in `auth`, or None when the token was refused or has `spare` seconds or less left."""
    how, found, value = fc_auth.held(auth, holder, "linear") or (None, None, None)
    if found != holder:  # nothing, or only the default workspace's
        raise SignInNeeded(f"Workspace {holder} is not connected to Linear: compose workspace connect {holder} --linear")
    if how == "key":
        fc_core.SECRET_VALUES.add(value)
        return value
    if not value.get("access"):
        raise SignInNeeded(_again(holder))
    _know(value, holder)
    spare = spare if value.get("refresh") else 0  # nothing can renew it: it is used to its end
    bearer = "Bearer " + value["access"]
    return bearer if bearer != refused and (value.get("expires_at") is None or value["expires_at"] - time.time() > spare) else None

def _renew(record):
    """Spend the sign-in's refresh token and put what came of it in `record`, which the caller saves at once: nothing else is done in between."""
    status, out = fc_signin.request(record["token_endpoint"], form={"grant_type": "refresh_token", "refresh_token": record["refresh"], "client_id": record["client_id"],
                                                                    "resource": MCP}) if record.get("refresh") else (400, {"error": "invalid_grant"})
    word = out.get("error") if status and 400 <= status < 500 and status != 429 else None
    if status == 200:
        record.update(_tokens(out))
    elif word in ("invalid_grant", "invalid_client", "unauthorized_client"):
        for name in ("access", "refresh", "expires_at", *(("client_id", "redirect_uri") if word != "invalid_grant" else ())):
            record.pop(name, None)
        record["lost_at"] = int(time.time())

def _waited_for(work):
    """work() in a thread that the end of the process waits for, so a refresh token is not spent and its successor lost; raises what it raised."""
    failed = []
    def run():
        try:
            work()
        except BaseException as e:  # noqa: BLE001  re-raised in the caller
            failed.append(e)
    t = threading.Thread(target=run, daemon=False)
    t.start()
    t.join()
    if failed:
        raise failed[0]

def header(path, holder, refused=None):
    """The whole Authorization value of the Linear connection that the workspace `holder` itself holds (fc_auth.held names the holder),
    never another workspace's in its place. A token is renewed first when it is about to end or is `refused`, the value Linear just turned
    away. One of UNSAVED is given as it is, and SignInNeeded when Linear refused it. SignInNeeded too when `holder` holds none, or its sign-in has ended; an OSError with one sentence when it could not be renewed now."""
    if record := UNSAVED.get(holder):
        if refused:
            raise SignInNeeded(_again(holder))
        return "Bearer " + record["access"]
    auth = fc_auth.read_auth(path)
    if value := _ready(auth, holder, refused, RENEW_SECONDS):
        return value
    left = _ready(auth, holder, refused, 0)
    now = {}  # what the thread below read and changed, and whether Linear took or ended the refresh token

    def renew():
        with fc_auth.change(path) as auth:  # the lock first: who cannot write here must not spend the refresh token
            now.update(auth=auth)
            if not _ready(auth, holder, refused, RENEW_SECONDS):  # else another command renewed it meanwhile
                record = auth["oauth"][holder]["linear"]
                old = record["access"]
                _renew(record)
                now.update(answered=record.get("access") != old)
    try:
        _waited_for(renew)
    except OSError as e:
        if now.get("answered"):
            raise SignInNeeded(f"The renewed Linear sign-in of workspace {holder} could not be saved in {fc_core.tilde(path)}, "
                               f"so sign in again: compose workspace connect {holder} --linear") from None
        if left:
            return left
        if isinstance(e, fc_auth.Busy):
            raise
        raise OSError(f"The Linear sign-in could not be renewed, because Compose could not write {fc_core.tilde(path)}.") from None
    if value := _ready(now["auth"], holder, refused, 0):
        return value
    raise ConnectionError("Linear did not answer, so its sign-in could not be renewed. Try again in a minute.")


# ---------- signing in and out ----------
class _Stop:
    """Ctrl-C, a SIGTERM (the app's Cancel) or a SIGHUP while `connect` signs in. The first one ends it with an exception, so that a sign-in that is
    not stored is revoked on the way out, and later ones change nothing. While `held` one only waits: it counts at the next `with`, or never when
    the sign-in was stored by then. `with` lets one in for its block, and holds again before the block's end is acted on."""
    SIGNALS = signal.SIGINT, signal.SIGTERM, signal.SIGHUP

    def __init__(self):
        self.held, self.came = False, None

    def __call__(self, sig, frame=None):
        if self.held:
            self.came = self.came or sig
            return
        self.held = True
        raise KeyboardInterrupt if sig == signal.SIGINT else SystemExit(128 + sig)

    def __enter__(self):
        self.held = False
        if self.came:
            self(self.came)

    def __exit__(self, *raised):
        self.held = True

_stop = _Stop()

def _tokens(out):
    """What is stored of a token reply, {} when it holds no usable access token. A token goes in a header, and http.client quotes a header it refuses in its error."""
    fine = lambda t: isinstance(t, str) and re.fullmatch(r"[!-~]+", t)
    if not fine(out.get("access_token")):
        return {}
    lasts = out.get("expires_in")
    return {"access": out["access_token"], **({"refresh": out["refresh_token"]} if fine(out.get("refresh_token")) else {}),
            "expires_at": int(time.time() + lasts) if isinstance(lasts, (int, float)) and 0 < lasts < 1e10 else None}

def _trouble(status, word=""):
    """NotConnected for a reply that does not carry the sign-in on."""
    if status is None or status == 429 or status >= 500:
        return fc_signin.NotConnected("Linear did not answer, so nothing was changed. Try again in a minute.")
    return fc_signin.NotConnected(f"Linear gave an answer Compose cannot use{'' if status < 300 else f' (error {status}' + (f', {word})' if word else ')')}, so nothing was changed. A pasted key works.")

def _https(url):
    return isinstance(url, str) and (url.startswith("https://") or bool(fc_signin.LOCAL) and url.startswith(fc_signin.LOCAL + "/"))

def _discover():
    """The metadata of the server that signs people in for MCP."""
    status, resource = fc_signin.request(urllib.parse.urljoin(MCP, "/.well-known/oauth-protected-resource/mcp"))
    servers = resource.get("authorization_servers")
    server = servers[0] if isinstance(servers, list) and servers else None
    if status != 200 or resource.get("resource") != MCP or not isinstance(server, str):
        raise _trouble(status)
    status, meta = fc_signin.request(server.rstrip("/") + "/.well-known/oauth-authorization-server")
    methods = meta.get("code_challenge_methods_supported")
    if status != 200 or meta.get("issuer") != server or not isinstance(methods, list) or "S256" not in methods \
            or not all(_https(meta.get(e)) for e in ("authorization_endpoint", "token_endpoint", "registration_endpoint")):
        raise _trouble(status)
    return meta

def _register(meta, redirect_uri):
    status, out = fc_signin.request(meta["registration_endpoint"], body={
        "client_name": "Compose", "client_uri": "https://github.com/prodoxx/compose", "redirect_uris": [redirect_uri], "application_type": "native",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"], "token_endpoint_auth_method": "none", "scope": "read write"})
    if status not in (200, 201) or not isinstance(out.get("client_id"), str) or not out["client_id"]:
        raise _trouble(status, fc_signin.error_word(out.get("error")))
    return out["client_id"]

def _person(path, workspace, record):
    """(name, Linear workspace, the names of the teams it can see or None) of who signed in, asked with `record` before it is stored. A person can
    limit a sign-in to some teams, and Linear does not say so. NotConnected when Linear does not say who it is; None when only the teams could not be asked."""
    UNSAVED[workspace] = record
    try:
        viewer = door(path, workspace, "{ viewer { id name organization { name } } }", {}, 20)["viewer"]
        who = fc_signin.plain(viewer["name"]), fc_signin.plain(viewer["organization"]["name"])
        try:
            teams = [fc_signin.plain(t["name"]) for t in door(path, workspace, "{ teams(first: 1000) { nodes { name } } }", {}, 20)["teams"]["nodes"]]
        except (RuntimeError, OSError, KeyError, TypeError):
            teams = None
        return (*who, teams)
    except SignInNeeded:
        raise fc_signin.NotConnected("Linear signed you in and then did not accept that sign-in, so nothing was changed. Try again, or use a key.") from None
    except (KeyError, TypeError):
        raise _trouble(200) from None
    except RuntimeError as e:  # one sentence of the door's
        raise fc_signin.NotConnected(f"{str(e).rstrip('.')}. Nothing was changed.") from None
    finally:
        del UNSAVED[workspace]

def sign_in(workspace, keep, registered=dict):
    """What `keep(record)` returns, called with the finished sign-in, which nothing has stored yet; when it raises, or is
    interrupted, the sign-in is revoked.
    `registered()` is what is held of an earlier registration, whose client is used again when it fits. fc_signin.NotConnected when it did not work."""
    meta = _discover()
    kept = registered()
    client = []

    def address(redirect_uri, state, challenge):
        same = kept.get("client_id") and (kept.get("redirect_uri"), kept.get("token_endpoint")) == (redirect_uri, meta["token_endpoint"])
        client.append(kept["client_id"] if same else _register(meta, redirect_uri))
        page = meta["authorization_endpoint"]
        return page + ("&" if "?" in page else "?") + urllib.parse.urlencode({
            "response_type": "code", "client_id": client[0], "redirect_uri": redirect_uri, "scope": "read write", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256", "resource": MCP})

    def finish(code, verifier, redirect_uri, query):
        if query.get("iss", meta["issuer"]) != meta["issuer"]:
            raise fc_signin.NotConnected("The answer to the sign-in did not come from Linear, so nothing was changed.")
        _stop.held = True  # once the code is sent there may be a sign-in to revoke, so its answer is waited for
        status, out = fc_signin.request(meta["token_endpoint"], form={"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                                                                      "redirect_uri": redirect_uri, "client_id": client[0], "resource": MCP})
        tokens = _tokens(out) if status == 200 else {}
        if not tokens:
            raise _trouble(status, fc_signin.error_word(out.get("error")))
        record = {"client_id": client[0], "redirect_uri": redirect_uri, "token_endpoint": meta["token_endpoint"],
                  **({"revocation_endpoint": meta["revocation_endpoint"]} if _https(meta.get("revocation_endpoint")) else {}), **tokens}
        _know(record, workspace)
        try:
            with _stop:
                if out.get("scope") is not None and "write" not in re.findall(r"[\w:]+", str(out["scope"])):
                    raise fc_signin.NotConnected("Linear allowed Compose to read only, and it must write too, so nothing was changed. Sign in again and allow both.")
                return keep(record)
        except BaseException as e:
            revoke(record, 5 if isinstance(e, Exception) else 2)  # who interrupted it waits for this
            raise

    return fc_signin.sign_in("Linear", address, finish)

def connect(path, workspace):
    """Sign `workspace` in to Linear in the browser, store it in the auth.json at `path`, and print who that is and the teams it can see. fc_signin.NotConnected when it did not work."""
    def registered():
        kept = fc_auth.read_auth(path).get("oauth", {}).get(workspace, {}).get("linear") or {}
        if not kept.get("access"):  # Linear may have forgotten a registration no sign-in uses: it is tried once more, and kept only with a finished sign-in
            with fc_auth.change(path) as auth:
                record = auth.get("oauth", {}).get(workspace, {}).get("linear") or {}
                for name in ("client_id", "redirect_uri") if not record.get("access") else ():
                    record.pop(name, None)
        return kept

    def store(record):
        who = _person(path, workspace, record)
        with fc_auth.change(path) as auth:
            _stop.held = True  # from here on it is stored: an interruption must neither undo that nor revoke it
            auth.get("workspaces", {}).get(workspace, {}).pop("linear", None)
            auth.setdefault("oauth", {}).setdefault(workspace, {})["linear"] = record
        return who

    global _stop
    _stop = _Stop()
    before = {s: signal.getsignal(s) for s in _Stop.SIGNALS}
    try:
        for s in before:
            signal.signal(s, _stop)
        name, org, teams = sign_in(workspace, store, registered)
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)
    forget(path, workspace)  # of the sign-in before this one, perhaps another person's
    print(f"Connected Linear workspace {org} as {name}")
    if teams is None:
        print("Compose could not ask Linear which teams it can see.")
    else:
        print("Teams it can see: " + (", ".join(teams[:5]) or "none") + (f" and {len(teams) - 5} more" if len(teams) > 5 else ""))

def revoke(record, seconds=5):
    """Tell Linear that a sign-in deleted here has ended, as far as it answers: the refresh token first, `seconds` each."""
    for kind in ("refresh", "access"):
        if record.get(kind) and record.get("revocation_endpoint"):
            fc_signin.request(record["revocation_endpoint"], form={"token": record[kind], "token_type_hint": kind + "_token", "client_id": record.get("client_id") or ""}, seconds=seconds)

def disconnect(path, workspace):
    """End `workspace`'s own browser sign-in, or remove its pasted key (fc_signin.remove_key), and print one line. fc_signin.NotConnected, with nothing changed, when it has neither."""
    with fc_auth.change(path) as auth:
        record = auth.get("oauth", {}).get(workspace, {}).pop("linear", None)
        if record:  # an older compose may have left a key beside it: both end
            auth.get("workspaces", {}).get(workspace, {}).pop("linear", None)
        left = fc_auth.held(auth, workspace, "linear")
    if not record:
        return fc_signin.remove_key(path, workspace, "linear", "Linear")
    forget(path, workspace)
    print(f"Signed workspace {workspace} out of Linear." + (" It uses the default workspace's Linear connection from now on." if left else ""))
    revoke(record)

def _whole(auth):
    """Whether the parsed auth.json has the shape every reader of it counts on."""
    of_dicts = lambda d: isinstance(d, dict) and all(isinstance(v, dict) for v in d.values())
    return isinstance(auth, dict) and of_dicts(auth.get("workspaces", {})) and of_dicts(auth.get("oauth", {})) and all(map(of_dicts, auth.get("oauth", {}).values()))

def command(action, path, workspace, linear, provider=None):
    """`compose workspace connect|disconnect`. What went wrong is one plain sentence on stderr, with exit 1."""
    if provider:
        sys.exit("A provider's key is only set or replaced: pbpaste | compose workspace key <name> --provider <provider>")
    if action == "connect" and not linear:
        sys.exit(f"OpenRouter takes a key: copy it at openrouter.ai/keys, then run: pbpaste | compose workspace key {workspace}")
    try:
        with fc_auth.change(path) as auth:  # a file that cannot be read or written is found now, not after the person approved in the browser
            if not _whole(auth):
                raise ValueError
        if linear:
            (connect if action == "connect" else disconnect)(path, workspace)
        else:
            fc_signin.remove_key(path, workspace, "openrouter", "OpenRouter")
    except (fc_signin.NotConnected, fc_auth.Busy) as e:
        sys.exit(str(e))
    except (OSError, ValueError, RecursionError):
        sys.exit(f"Compose could not read or change its saved keys: check that {fc_core.tilde(path)} is yours to write and not damaged.")
