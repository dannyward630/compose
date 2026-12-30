"""OpenRouter by a browser sign-in: it gives a key like one a person makes there by hand, which is stored as a pasted one is and noted as
signed in (fc_auth.mark_browser). OpenRouter deletes a key only for a management key, so Compose cannot delete the key it got: it says where to."""
import re, sys, urllib.parse
import fc_auth, fc_core, fc_signin

PAGE = "https://openrouter.ai/auth"
EXCHANGE = "https://openrouter.ai/api/v1/auth/keys"


def label(workspace):
    """The name OpenRouter's page suggests for the key, 100 characters at most: the person can change it there."""
    return f"Compose ({workspace})"[:100]

def left_there(workspace, sign_in="sign-in", which="it"):
    """The sentence for a key Compose no longer has. The app knows it by the address at its end."""
    return f'The key the {sign_in} made, named "{label(workspace)}" unless you changed that, still exists at OpenRouter: delete {which} at openrouter.ai/settings/keys.'

def left_by_pasting(path, workspace, kind, key):
    """left_there after a space, when storing the pasted `key` of `kind` takes the place of another one from a sign-in, else "". Ask before it is stored."""
    if kind != "openrouter":  # nothing is read for it: a Figma token is saved beside a damaged auth.json too
        return ""
    auth = fc_auth.read_auth(path)
    signed_in = fc_auth.browser_key(auth, workspace, kind) == workspace
    return " " + left_there(workspace) if signed_in and auth["workspaces"][workspace][kind] != key else ""

def listed(auth, workspace):
    """What the list of workspaces says of `workspace`'s OpenRouter."""
    own = auth.get("workspaces", {}).get(workspace, {})
    if key := own.get("openrouter"):
        return ("openrouter signed in, key …" if fc_auth.browser_key(auth, workspace, "openrouter") else "openrouter key …") + key[-4:]
    return "openrouter key " + ("not set" if "openrouter" in own else "harness auth stores" if workspace == "default" else "inherits default")

def _trouble(status, workspace):
    """NotConnected for an answer to the exchange that holds no key Compose can use."""
    unsure = f' If the sign-in made a key, named "{label(workspace)}" unless you changed that, delete it at openrouter.ai/settings/keys.' if status is None or status == 200 or status >= 500 else ""
    if status is None or status == 429 or status >= 500:
        return fc_signin.NotConnected("OpenRouter did not answer, so nothing was changed. Try again in a minute." + unsure)
    if status == 403:
        return fc_signin.NotConnected("OpenRouter did not accept the sign-in, perhaps because it took too long, so nothing was changed. Try again.")
    return fc_signin.NotConnected(f"OpenRouter gave an answer Compose cannot use{'' if status < 300 else f' (error {status})'}, so nothing was changed. A pasted key works." + unsure)

def connect(path, workspace):
    """Sign `workspace` in to OpenRouter in the browser, store the key in the auth.json at `path`, and print one line. fc_signin.NotConnected
    when it did not work; an interruption says what was left and exits. The key held before stays until the new one is stored."""
    left = []  # what to say of a key that was made and not stored

    def address(redirect_uri, state, challenge):
        return PAGE + "?" + urllib.parse.urlencode({"callback_url": redirect_uri, "code_challenge": challenge, "code_challenge_method": "S256",
                                                    "state": state, "key_label": label(workspace)})

    def finish(code, verifier, redirect_uri, query):
        stop.held = True  # once the code is sent there may be a key to tell of, so its answer is waited for
        status, out = fc_signin.request(EXCHANGE, body={"code": code, "code_verifier": verifier, "code_challenge_method": "S256"})
        key = out.get("key")
        if status != 200 or not isinstance(key, str) or not re.fullmatch(r"[!-~]{8,512}", key):  # it goes in headers, and http.client quotes a header it refuses
            raise _trouble(status, workspace)
        fc_core.SECRET_VALUES.add(key)
        left.append(left_there(workspace))
        try:
            with stop:
                with fc_auth.change(path) as auth:
                    stop.held = True  # from here on it is stored: an interruption must not undo that
                    replaced = fc_auth.browser_key(auth, workspace, "openrouter") == workspace
                    fc_auth.put_key(auth, workspace, "openrouter", key)
                    fc_auth.mark_browser(auth, workspace, "openrouter")
        except (OSError, ValueError, RecursionError) as e:
            why = str(e) if isinstance(e, fc_auth.Busy) else f"Compose could not save the key in {fc_core.tilde(path)}, so nothing was changed."
            raise fc_signin.NotConnected(f"{why} {left[0]}") from None
        return replaced

    try:
        with fc_signin.stoppable() as stop:
            replaced = fc_signin.sign_in("OpenRouter", address, finish, stateless_no=True)
    except (KeyboardInterrupt, SystemExit) as e:
        print(" ".join(["Stopped, so nothing was changed.", *left]), file=sys.stderr)
        raise SystemExit(130 if isinstance(e, KeyboardInterrupt) else e.code) from None
    print(f"Connected workspace {workspace} to OpenRouter." + (" " + left_there(workspace, "sign-in before", "the older one") if replaced else ""))

def disconnect(path, workspace):
    """Remove `workspace`'s own OpenRouter key here (fc_signin.remove_key), and say so when one from a sign-in still exists there."""
    if fc_signin.remove_key(path, workspace, "openrouter", "OpenRouter"):
        print(left_there(workspace))
