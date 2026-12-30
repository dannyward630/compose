"""Make or repoint the links compose owns; never touch a real file, never write a shell rc file."""
import json
import os
import re
import sys
from pathlib import Path
import fc_accounts
import fc_checks
import fc_choice
import fc_core
import fc_harness


def ensure_link(link, target):
    """(state, line): state is linked, repointed, ok, or refused (a real file or directory is there)."""
    link, target = Path(link), Path(target)
    if link.is_symlink():
        if os.readlink(link) == str(target):
            return "ok", f"ok {link} -> {target}"
        was = os.readlink(link)
        link.unlink()
        link.symlink_to(target)
        return "repointed", f"repointed {link} -> {target} (was {was})"
    if link.exists():
        kind = "directory" if link.is_dir() else "file"
        return "refused", f"refused {link}: a real {kind} is there, not touching it"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    return "linked", f"linked {link} -> {target}"

def write_commands(key, checkout):
    """Write each missing or stale command copy (fc_checks.command_copies) with its source's bytes, making its folder; a
    symlink or directory in a copy's place is refused untouched. One line per copy: wrote, ok, or refused."""
    lines = []
    for copy, source in fc_checks.command_copies(key, checkout):
        if copy.is_symlink() or copy.is_dir():
            lines.append(f"refused {copy}: a real {'symlink' if copy.is_symlink() else 'directory'} is there, not touching it")
        elif copy.is_file() and copy.read_bytes() == source.read_bytes():
            lines.append(f"ok {copy}")
        else:
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(source.read_bytes())
            lines.append(f"wrote {copy}")
    return lines

def _write(path, text):
    """Write a file of the person's own as it is, through a link to it: an added account's leads to theirs, and replacing the link would cut the two apart."""
    path = path.resolve()
    fc_core.atomic_write(path, text, keep_secrets=True, mode=path.stat().st_mode & 0o777 if path.exists() else None)

def write_hooks(key, checkout):
    """Write compose's hook groups (fc_harness.hook_groups) into the row's hooks file, merged into what is there, never replaced:
    a missing file is written as {"hooks": {<event>: [groups]}}; per event a wanted group matches the first existing group with the
    same matcher (both absent counts as the same) whose first handler's command ends in /bin/compose" <sub> for the same sub, so the
    two PreToolUse guard groups are told apart by matcher, is replaced in place when it differs and kept when equal, and a wanted
    group with no match is appended after the event's other groups, so groups that are not compose's keep their content and index.
    Other events and keys are kept. Written with _write, indent=2, only when the content changed; returns the written
    paths, [] when nothing changed. A file that is not valid JSON exits naming it, and nothing is written."""
    want = fc_harness.hook_groups(key, checkout)
    if not want:
        return []
    path = fc_harness.home_dir(key) / fc_harness.HARNESSES[key]["hooks_file"]
    if path.exists():
        try:
            doc = json.loads(path.read_text())
        except json.JSONDecodeError as e:
            raise SystemExit(f"{path}: {e}")
    else:
        doc = {}
    hooks = doc.setdefault("hooks", {})
    changed = False
    for ev, groups in want.items():
        existing = list(hooks.get(ev, ()))
        for g in groups:
            sub = g["hooks"][0]["command"].rsplit('" ', 1)[1]
            i = next((j for j, e in enumerate(existing) if e.get("matcher") == g.get("matcher")
                      and (e.get("hooks") or [{}])[0].get("command", "").endswith(f'/bin/compose" {sub}')), None)
            if i is None:
                existing.append(g)
                changed = True
            elif existing[i] != g:
                existing[i] = g
                changed = True
        hooks[ev] = existing
    if not changed:
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, json.dumps(doc, indent=2) + "\n")
    return [path]

def trust_hooks(key, checkout, home=None):
    """Merge a trust record for each of compose's hook handlers found in the hooks file (fc_checks.hook_records) into the row's
    trust file: a missing key is appended as [hooks.state.<json key>] with trusted_hash, a wrong hash has only its trusted_hash
    line replaced, every other byte stays. Written with _write only on change; returns the written paths. Invalid
    TOML, or a header not found as text, exits naming the file and nothing is written."""
    path = Path(home or fc_harness.home_dir(key)) / fc_harness.HARNESSES[key]["trust_file"]
    text = old = path.read_text() if path.exists() else ""
    try:
        state = fc_checks.trust_state(text)
    except ValueError as e:
        raise SystemExit(f"{path}: {e}")
    for _, k, h in fc_checks.hook_records(key, checkout, home):
        if k is None or state.get(k, {}).get("trusted_hash") == h:
            continue
        header = f"[hooks.state.{json.dumps(k)}]"
        if k not in state:
            text += ("\n" if text else "") + f"{header}\ntrusted_hash = {json.dumps(h)}\n"
            continue
        m = re.search(r"^" + re.escape(header) + r"[ \t]*(?:#.*)?\n((?:(?!\[).*\n?)*)", text, re.M)
        body = m and re.sub(r"^trusted_hash[ \t]*=.*$", lambda _: f"trusted_hash = {json.dumps(h)}", m.group(1), count=1, flags=re.M)
        if not m or body == m.group(1):
            raise SystemExit(f"{path}: no {header} with a trusted_hash line to update")
        text = text[:m.start(1)] + body + text[m.end(1):]
    if text == old:
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, text)
    return [path]

def trust_account(key, home=None):
    """Bring the added account of `key` in `home` (default: the folder the program's variable names) up to date before the program starts there: what it shares
    (fc_accounts.prepare), and the trust of compose's hooks, which Codex records by folder. Nothing on the program's own sign-in. Exits as trust_hooks does."""
    home = home or os.environ.get(fc_accounts.PROGRAMS.get(key, ""))
    if not fc_accounts.holds(home):
        return
    try:
        fc_accounts.prepare(key, home)
    except OSError as e:
        raise SystemExit(f"compose could not bring the account in {home} up to date: {e}")
    row = fc_harness.HARNESSES.get(key, {})
    if not row.get("hooks"):
        return
    try:
        trust_hooks(key, fc_core.CLI_CHECKOUT, home)
    except (ValueError, OSError) as e:
        raise SystemExit(f"compose could not have its hooks trusted in {home} ({row['hooks_file']}, {row['trust_file']}): {e}")

def ready_account(program):
    """Before a teammate starts in `program` on an added account: its terminal keeps the account (fc_choice.check_shell), and what it shares and compose's hooks are there. Exits saying why not."""
    if fc_accounts.in_use(program):
        try:
            fc_choice.check_shell({program: os.environ[fc_accounts.PROGRAMS[program]]})
        except ValueError as e:
            raise SystemExit(str(e))
        trust_account(program)

def trust_signed_in(account):
    """trust_account after a sign-in, which stands whatever happens here: the start of a teammate tries again."""
    try:
        trust_account(account["program"], fc_accounts.home(account["id"]))
    except SystemExit as e:
        print(f"This account is signed in but not ready yet: {e}", file=sys.stderr)

def relink_owned(checkout):
    """ensure_link for each fc_checks.owned_links(checkout), then the command copies of each installed harness row; one line
    per link naming it and its state, then one <name> commands line per copy."""
    lines = []
    for name, link, target in fc_checks.owned_links(checkout):
        lines.append(f"{name}: {ensure_link(link, target)[1]}")
    for key in fc_harness.installed():
        for line in write_commands(key, checkout):
            lines.append(f"{fc_harness.HARNESSES[key]['name']} commands: {line}")
    return lines

def path_line():
    """The PATH line for the shell profile when ~/.local/bin is not on PATH, else None."""
    local = str(Path.home() / ".local" / "bin")
    if any(os.path.expanduser(p) == local for p in os.environ.get("PATH", "").split(os.pathsep)):
        return None
    return 'export PATH="$HOME/.local/bin:$PATH"'
