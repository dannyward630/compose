"""Linear by a browser sign-in: signing in and out, the Authorization value every Linear call sends, and the one place that sends a
GraphQL request to Linear. compose registers itself with Linear's own server (MCP), once for each workspace."""
import http.client, json, os, re, sys, threading, time, urllib.error, urllib.parse, urllib.request
import fc_auth, fc_core, fc_signin

MCP = "https://mcp.linear.app/mcp"  # what the sign-in is for; its published metadata names every other address
LINEAR_URL = "https://api.linear.app/graphql"
RENEW_SECONDS = 60  # a token with less time left is renewed first
TOKENS = {}  # every access token this process has read -> the workspace that holds it: what tells one from a pasted key in fc_config.LINEAR_KEY
UNSAVED = {}  # workspace -> (the access token still in auth.json, the sign-in as renewed here) when the renewal could not be saved


class SignInNeeded(RuntimeError):
    """The browser sign-in has ended; the text is one sentence with the command that signs in again."""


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


# ---------- calls ----------
def post(authorization, query, variables, seconds=20):
    """The open reply of one GraphQL request to Linear, raising what urlopen raises: the one place that chooses how Linear's API is reached."""
    req = urllib.request.Request(os.environ.get("LINEAR_URL") or LINEAR_URL, data=json.dumps({"query": query, "variables": variables}).encode(),
                                 headers={"Content-Type": "application/json"})
    req.add_unredirected_header("Authorization", authorization)  # a redirect gets neither the credential nor the query
    return urllib.request.urlopen(req, timeout=seconds)

def turned_away(status, out):
    """Whether Linear did not take the credential, by the reply's HTTP status and its parsed body: nothing of the call ran then."""
    errors = out.get("errors") if isinstance(out, dict) else None
    return status == 401 or any(isinstance(e, dict) and (e.get("extensions") or {}).get("code") == "AUTHENTICATION_ERROR" for e in (errors if isinstance(errors, list) else ()))

def _ready(auth, workspace, refused, spare, own):
    """The Authorization value `auth` holds, or None when the token was refused or has `spare` seconds or less left. SignInNeeded when none
    is held, or with `own` when only the default workspace holds one."""
    held = fc_auth.held(auth, workspace, "linear")
    if not held or own and held[1] != workspace:
        raise SignInNeeded(f"Workspace {workspace} is not connected to Linear: compose workspace connect {workspace} --linear")
    how, holder, value = held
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

def _read(path):
    return _mended(fc_auth.read_auth(path))

def _mended(auth):
    """`auth` with the renewals this process could not save, while the token each replaced is still the one stored."""
    for workspace, (old, record) in UNSAVED.items():
        if ((auth.get("oauth", {}).get(workspace, {}).get("linear") or {}).get("access")) == old:
            auth["oauth"][workspace]["linear"] = dict(record)
    return auth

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

def header(path, workspace, refused=None):
    """The whole Authorization value for `workspace`'s Linear calls, renewed first when it is about to end or is `refused`, the value Linear
    just turned away. SignInNeeded when the sign-in has ended; an OSError with one sentence when it could not be renewed now."""
    return _value(path, workspace, refused, False)

def own_header(path, workspace, refused=None):
    """header, for what `workspace` itself holds: SignInNeeded instead of the default workspace's."""
    return _value(path, workspace, refused, True)

def _value(path, workspace, refused, own):
    auth = _read(path)
    if value := _ready(auth, workspace, refused, RENEW_SECONDS, own):
        return value
    left = _ready(auth, workspace, refused, 0, own)
    now, spent = {}, []  # what the thread below read and changed; (workspace, access token in auth.json, record) once Linear answered

    def renew():
        with fc_auth.change(path) as auth:  # the lock first: who cannot write here must not spend the refresh token
            stored = {ws: (kinds.get("linear") or {}).get("access") for ws, kinds in auth.get("oauth", {}).items()}
            now.update(auth=_mended(auth))
            if not _ready(auth, workspace, refused, RENEW_SECONDS, own):  # else another command renewed it meanwhile
                _, holder, record = fc_auth.held(auth, workspace, "linear")
                old = record["access"]
                _renew(record)
                if record.get("access") != old:
                    spent.append((holder, stored[holder], record))
    try:
        _waited_for(renew)
    except OSError as e:
        if spent:
            holder, old, record = spent[0]
            UNSAVED[holder] = (old, record)
            if record.get("access"):
                print(f"The renewed Linear sign-in of workspace {holder} could not be saved in {fc_core.tilde(path)}, so it lasts for this command only.", file=sys.stderr)
        elif left:
            return left
        elif isinstance(e, fc_auth.Busy):
            raise
        else:
            raise OSError(f"The Linear sign-in could not be renewed, because Compose could not write {fc_core.tilde(path)}.") from None
    if value := _ready(now["auth"], workspace, refused, 0, own):
        return value
    raise ConnectionError("Linear did not answer, so its sign-in could not be renewed. Try again in a minute.")


# ---------- signing in and out ----------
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

def _person(authorization):
    """(name, Linear workspace) of who signed in, as Linear's ordinary API answers it. NotConnected when it does not take the sign-in."""
    try:
        try:
            r = post(authorization, "{ viewer { id name organization { name } } }", {})
        except urllib.error.HTTPError as e:
            r = e
        with r:
            status, text = r.code, r.read(fc_signin.BODY_LIMIT)
    except (OSError, ValueError, http.client.HTTPException):
        raise _trouble(None) from None
    try:
        out = json.loads(text)
    except (ValueError, RecursionError):
        out = None
    if turned_away(status, out):
        raise fc_signin.NotConnected("Linear signed you in, but its ordinary service did not take the sign-in, so nothing was changed. A pasted key works.")
    try:
        viewer = out["data"]["viewer"]
        return fc_signin.plain(viewer["name"]), fc_signin.plain(viewer["organization"]["name"])
    except (KeyError, TypeError):
        raise _trouble(status) from None

def connect(path, workspace):
    """Sign `workspace` in to Linear in the browser, store it in the auth.json at `path`, and print one line. fc_signin.NotConnected when it did not work."""
    meta = _discover()
    kept = fc_auth.read_auth(path).get("oauth", {}).get(workspace, {}).get("linear") or {}
    client = []
    if not kept.get("access"):  # Linear may have forgotten a registration no sign-in uses: it is tried once more, and kept only with a finished sign-in
        with fc_auth.change(path) as auth:
            record = auth.get("oauth", {}).get(workspace, {}).get("linear") or {}
            for name in ("client_id", "redirect_uri") if not record.get("access") else ():
                record.pop(name, None)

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
        status, out = fc_signin.request(meta["token_endpoint"], form={"grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                                                                      "redirect_uri": redirect_uri, "client_id": client[0], "resource": MCP})
        tokens = _tokens(out) if status == 200 else {}
        if not tokens:
            raise _trouble(status, fc_signin.error_word(out.get("error")))
        record = {"client_id": client[0], "redirect_uri": redirect_uri, "token_endpoint": meta["token_endpoint"],
                  **({"revocation_endpoint": meta["revocation_endpoint"]} if _https(meta.get("revocation_endpoint")) else {}), **tokens}
        _know(record, workspace)
        try:
            if out.get("scope") is not None and "write" not in re.findall(r"[\w:]+", str(out["scope"])):
                raise fc_signin.NotConnected("Linear allowed Compose to read only, and it must write too, so nothing was changed. Sign in again and allow both.")
            who = _person("Bearer " + record["access"])
            with fc_auth.change(path) as auth:
                auth.get("workspaces", {}).get(workspace, {}).pop("linear", None)
                auth.setdefault("oauth", {}).setdefault(workspace, {})["linear"] = record
        except Exception:
            revoke(record)
            raise
        return who

    name, org = fc_signin.sign_in("Linear", address, finish)
    print(f"Connected Linear workspace {org} as {name}")

def revoke(record):
    """Tell Linear that a sign-in deleted here has ended, as far as it answers: the refresh token first, 5 seconds each."""
    for kind in ("refresh", "access"):
        if record.get(kind) and record.get("revocation_endpoint"):
            fc_signin.request(record["revocation_endpoint"], form={"token": record[kind], "token_type_hint": kind + "_token", "client_id": record.get("client_id") or ""}, seconds=5)

def disconnect(path, workspace):
    """End `workspace`'s own browser sign-in, or remove its pasted key (fc_signin.remove_key), and print one line. fc_signin.NotConnected, with nothing changed, when it has neither."""
    with fc_auth.change(path) as auth:
        record = auth.get("oauth", {}).get(workspace, {}).pop("linear", None)
        if record:  # an older compose may have left a key beside it: both end
            auth.get("workspaces", {}).get(workspace, {}).pop("linear", None)
        left = fc_auth.held(auth, workspace, "linear")
    if not record:
        return fc_signin.remove_key(path, workspace, "linear", "Linear")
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
