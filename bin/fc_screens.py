"""The questions an agent program stops at, named from what its pane shows: Claude Code 2.1.358, Codex 0.163.0 and pi 1.3.0. The Compose
app answers them (its Screens.swift reads the same screens); compose only names one, presses nothing, and types nothing into it."""
import fc_fleet

PERSONS = ("trust", "bypass", "sign_in", "imports")  # only the person answers these, never an agent
_TO_CANCEL = "enter to confirm · esc to cancel"
_DIALOGS = (  # program, ask, title, last line, and for one that names its folder under the title: the words from there to its first choice
    ("claude", "trust", "Trust this folder?", _TO_CANCEL,
     "Files here can run code without asking. Learn more: https://code.claude.com/docs/en/permissions No, exit"),
    ("claude", "bypass", "WARNING: Claude Code running in Bypass Permissions mode", _TO_CANCEL, None),
    ("claude", "mcp", "New MCP server found in this project:", "enter to confirm · esc to reject", None),
    ("claude", "imports", "Allow external CLAUDE.md file imports?", "enter to confirm · esc to disable", None),
    ("pi", "trust", "Trust project folder?", "↑↓ navigate  enter select  escape/ctrl+c cancel",
     "This allows pi to load .pi settings and resources, install missing project packages, and execute project extensions. Trust Trust parent folder ("))
_CODEX_TRUST = ("Trust this folder? Codex can read, edit, and run files here, subject to your permission settings. Folder settings can run code automatically, even "
                "without a model request. Continue only if you trust these files. Your trust decision will be saved. 1. Trust and continue")

def _squash(text):
    """Without its spaces: a narrow pane wraps anywhere."""
    return "".join(text.split())

def _is_rule(line):
    return len(line) >= 10 and set(line) == {"─"}

def _folder(lines, after):
    """{"folder": path} when lines[1] is a whole path and `after` follows it at once: with anything else there the path may go on, or the answer reach further."""
    path = lines[1] if len(lines) > 1 else ""
    whole = path.startswith("/") and "…" not in path and "..." not in path
    return {"folder": path} if whole and _squash("".join(ln.lstrip("❯›→> ") for ln in lines[2:])).startswith(_squash(after)) else {}

def known(text):
    """{"ask", "program"}, and "folder" when the screen names it for sure, of the question this screen ends on; None when it ends on none:
    the same words in a conversation or a file have more below them."""
    lines = [ln for raw in text.splitlines() if (ln := raw.strip())]
    while lines and _is_rule(lines[-1]):  # pi draws one below its question
        lines.pop()
    rules = [i for i, ln in enumerate(lines) if _is_rule(ln)]
    if rules:
        shown = lines[rules[-1] + 1:]
        words = _squash("".join(shown))
        for program, ask, title, last, after in _DIALOGS:
            if words.startswith(_squash(title)) and words.endswith(_squash(last)):
                return {"ask": ask, "program": program, **(_folder(shown, after) if after else {})}
        if len(rules) > 1 and lines[rules[-2] + 1].startswith("❯") and shown[-1].endswith("Not logged in · run /login"):  # under its prompt box
            return {"ask": "sign_in", "program": "claude"}
    words = _squash("".join(lines))
    if words.endswith(_squash("enter continue · esc quit")) and _squash("Trust this folder? Codex can read, edit, and run files here") in words:
        heads = [i for i, ln in enumerate(lines) if ln == "Folder access"]
        return {"ask": "trust", "program": "codex", **(_folder(lines[heads[-1]:], _CODEX_TRUST) if heads else {})}
    if words.endswith(_squash("Press enter to continue")) and _squash("Sign in with ChatGPT to use Codex") in words:
        return {"ask": "sign_in", "program": "codex"}
    return None

def persons(words):
    """Whether what fc_fleet.dialog says of a pane is a question only the person answers, told from the words alone."""
    return words.startswith(tuple(title for _, ask, title, *_ in _DIALOGS if ask in PERSONS)) or "Trust this folder? Codex can" in words

def look(name):
    """The agent's screen now, one call to the host; "" when it cannot be read."""
    return fc_fleet.read(name, lines=60, source="visible")

def on(name):
    """The question the agent's pane ends on, as `known` names it."""
    return known(look(name))
