"""Linear by a browser sign-in: signing in and out, and the Authorization value every Linear call sends."""
import fc_auth, fc_signin


class SignInNeeded(RuntimeError):
    """The browser sign-in has ended; the text is one sentence with the command that signs in again."""


def connect(path, workspace):
    """Sign `workspace` in to Linear in the browser, store it in the auth.json at `path`, and print one line. fc_signin.NotConnected when it did not work."""
    raise fc_signin.NotConnected("Linear cannot be connected in the browser yet.")

def disconnect(path, workspace):
    """Forget `workspace`'s browser sign-in and print one line. fc_signin.NotConnected, with nothing changed, when it has none."""
    raise fc_signin.NotConnected("Linear cannot be connected in the browser yet.")

def header(path, workspace, refused=None):
    """The whole Authorization value for `workspace`'s Linear calls. `refused` is the value Linear just turned away."""
    held = fc_auth.held(fc_auth.read_auth(path), workspace, "linear")
    if held and held[0] == "key":
        return held[2]
    raise fc_signin.NotConnected("Linear cannot be connected in the browser yet.")
