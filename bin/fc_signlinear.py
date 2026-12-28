"""Linear by a browser sign-in: signing in and out, and the Authorization value every Linear call sends."""
import json, os, sys, urllib.request
import fc_auth, fc_core, fc_signin


class SignInNeeded(RuntimeError):
    """The browser sign-in has ended; the text is one sentence with the command that signs in again."""


def connect(path, workspace):
    """Sign `workspace` in to Linear in the browser, store it in the auth.json at `path`, and print one line. fc_signin.NotConnected when it did not work."""
    raise fc_signin.NotConnected("Linear cannot be connected in the browser yet.")

def disconnect(path, workspace):
    """End `workspace`'s own browser sign-in, or remove its pasted key (fc_signin.remove_key), and print one line. fc_signin.NotConnected, with nothing changed, when it has neither."""
    raise fc_signin.NotConnected("Linear cannot be connected in the browser yet.")

def header(path, workspace, refused=None):
    """The whole Authorization value for `workspace`'s Linear calls. `refused` is the value Linear just turned away."""
    held = fc_auth.held(fc_auth.read_auth(path), workspace, "linear")
    if held and held[0] == "key":
        return held[2]
    raise fc_signin.NotConnected("Linear cannot be connected in the browser yet.")

def post(authorization, query, variables, seconds=20):
    """The open reply of one GraphQL request to Linear; raises what urlopen raises."""
    return urllib.request.urlopen(urllib.request.Request(
        os.environ.get("LINEAR_URL") or "https://api.linear.app/graphql", data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Content-Type": "application/json", "Authorization": authorization}), timeout=seconds)

def command(action, path, workspace, linear, provider=None):
    """`compose workspace connect|disconnect`. What went wrong is one plain sentence on stderr, with exit 1."""
    if provider:
        sys.exit("A provider's key is only set or replaced: pbpaste | compose workspace key <name> --provider <provider>")
    if action == "connect" and not linear:
        sys.exit(f"OpenRouter takes a key: copy it at openrouter.ai/keys, then run: pbpaste | compose workspace key {workspace}")
    try:
        with fc_auth.change(path):  # a file that cannot be read or written is found now, not after the person approved in the browser
            pass
        if linear:
            (connect if action == "connect" else disconnect)(path, workspace)
        else:
            fc_signin.remove_key(path, workspace, "openrouter", "OpenRouter")
    except (fc_signin.NotConnected, fc_auth.Busy) as e:
        sys.exit(str(e))
    except (OSError, ValueError):
        sys.exit(f"Compose could not read or change its saved keys: check that {fc_core.tilde(path)} is yours to write and not damaged.")
