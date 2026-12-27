"""OpenRouter by a browser sign-in: it hands compose a key of its own, kept where a pasted one is."""
import fc_signin


def connect(path, workspace):
    """Sign `workspace` in to OpenRouter in the browser, store its key in the auth.json at `path`, and print one line. fc_signin.NotConnected when it did not work."""
    raise fc_signin.NotConnected("OpenRouter cannot be connected in the browser yet.")

def disconnect(path, workspace):
    """Forget the key `workspace` got from the browser and print one line. fc_signin.NotConnected, with nothing changed, when it has none."""
    raise fc_signin.NotConnected("OpenRouter cannot be connected in the browser yet.")
