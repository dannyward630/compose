"""Run one setup step: the setup flow goes through run_step."""
import shlex, subprocess
import fc_core, fc_proc, fc_config, fc_checks, fc_host, fc_keys, fc_steps, fc_links, fc_pi, fc_harness


# The write rows' writers: each compose link row makes its own owned link, pi gets its openrouter-fast provider, the .env its TEXT_MODEL lines.
def link_writer(name):
    """Make only the owned link named name, with the link and target fc_checks.owned_links gives that row; its one line."""
    return lambda checkout: fc_links.ensure_link(*next((link, target) for n, link, target in fc_checks.owned_links(checkout) if n == name))[1]

WRITERS = {
    "pi openrouter-fast provider": lambda checkout: fc_pi.declare_provider(fc_pi.PI_MODELS),
    "compose CLI link": link_writer("compose CLI link"),
    "compose skill link": link_writer("compose skill link"),
    **{f"{r['name']} skill link": link_writer(f"{r['name']} skill link") for k in fc_harness.rows() for r in (fc_harness.HARNESSES[k],)},
    **{f"{fc_harness.HARNESSES[k]['name']} commands": (lambda checkout, k=k: fc_links.write_commands(k, checkout)) for k in fc_harness.rows()},
    **{f"{fc_harness.HARNESSES[k]['name']} hooks": (lambda checkout, k=k: [str(p) for p in fc_links.write_hooks(k, checkout) + fc_links.trust_hooks(k, checkout)])
       for k in fc_harness.rows() if fc_harness.HARNESSES[k].get("hooks")},
    "bp link": link_writer("bp link"),
    "TEXT_MODEL lines": lambda checkout: fc_pi.write_text_model(fc_config.ENV_FILE),
}

PREVIEWS = {
    "pi openrouter-fast provider": lambda checkout: fc_pi.preview_provider(fc_pi.PI_MODELS),
    "compose CLI link": lambda checkout: next(f"would link {link} -> {target}" for n, link, target in fc_checks.owned_links(checkout) if n == "compose CLI link"),
    "compose skill link": lambda checkout: next(f"would link {link} -> {target}" for n, link, target in fc_checks.owned_links(checkout) if n == "compose skill link"),
    **{f"{r['name']} skill link": (lambda checkout, r=r: next(f"would link {link} -> {target}" for n, link, target in fc_checks.owned_links(checkout) if n == f"{r['name']} skill link"))
       for k in fc_harness.rows() for r in (fc_harness.HARNESSES[k],)},
    **{f"{fc_harness.HARNESSES[k]['name']} commands": (lambda checkout, k=k: "; ".join(f"would write {copy}" for copy, _ in fc_checks.command_copies(k, checkout)))
       for k in fc_harness.rows()},
    **{f"{fc_harness.HARNESSES[k]['name']} hooks": (lambda checkout, k=k: f"would write {fc_harness.home_dir(k) / fc_harness.HARNESSES[k]['hooks_file']} and trust compose's hooks in {fc_harness.home_dir(k) / fc_harness.HARNESSES[k]['trust_file']}")
       for k in fc_harness.rows() if fc_harness.HARNESSES[k].get("hooks")},
    "bp link": lambda checkout: next(f"would link {link} -> {target}" for n, link, target in fc_checks.owned_links(checkout) if n == "bp link"),
    "TEXT_MODEL lines": lambda checkout: f"would append {', '.join(fc_pi.TEXT_MODEL_DEFAULTS)} to {fc_config.ENV_FILE}",
}

def run_step(row, checkout, yes, claude, terminal, dry=False, limit=None):
    """(state, line): state is ok, claude, skipped, manual, done, or failed; the line never holds a key value or the
    step's name (the header above it shows both). A passing check is never run (ok). A claude row without claude waits
    (claude, no line). manual, key, and interactive-without-terminal rows are never run (manual or skipped, the line
    says what to do by hand), a designer row is skipped under yes; run and interactive rows shell out to install, write
    rows call their writer, then the check runs again: done rows have an empty line but a write row keeps its writer's
    line, and a failed run or interactive row ends with the install to run by hand after the last error line, or just
    that install; a failed write row keeps its writer's line, else the check's detail, else no line; every line shows
    ~/ wherever the home directory followed by / appears in it. With `limit` a run row's install ends after that many seconds, with a
    subprocess.TimeoutExpired, and all it started ends with it, also when compose itself is told to end."""
    state, line = _run_step(row, checkout, yes, claude, terminal, dry, limit)
    return state, fc_core.tilde(line)

def _run_step(row, checkout, yes, claude, terminal, dry=False, limit=None):
    name, _, install, level, needs_claude, mode = row
    hand = fc_steps.by_hand(install)
    ok, detail = fc_steps.check(row, checkout)
    if ok:
        return "ok", ""
    if detail == fc_steps.NO_ANSWER:  # what hangs now would hang its own install
        return "failed", f"{detail}; try again with compose setup"
    if detail in fc_steps.REMEDY:
        return "manual", fc_steps.REMEDY[detail]
    if needs_claude and not claude:
        return "claude", ""
    if mode == "manual":
        return "manual", f"run by hand: {hand}"
    if mode == "key":
        kind = next((k for k in ("openrouter", "linear", "figma") if k in name.lower()), "")
        return "skipped", fc_keys.skipped_line(kind, fc_config.WORKSPACE) or install
    if level == "designer" and yes:
        return "skipped", "designer extra, skipped"
    if mode == "trust" and yes and fc_steps.asks_trust():  # nobody was asked, and it would stop every start of Codex
        return "skipped", fc_steps.TRUST_LATER
    if mode == "interactive" and not terminal:
        return "skipped", f"run by hand: {hand}"
    if dry:
        if mode == "write":
            return "would", PREVIEWS[name](checkout)
        if mode == "interactive":
            return "would", f"would run: {install} (it takes the terminal)"
        return "would", f"would run: {install}" if hand == install else "would set it up"
    said = ""
    if mode == "write":
        got = WRITERS[name](checkout)
        said = "; ".join(got) if isinstance(got, list) else got
    elif mode in ("run", "trust"):
        # a row's `herdr` is the one compose runs, whichever PATH finds first
        line = f'herdr() {{ command {shlex.quote(fc_host.herdr_bin())} "$@"; }}; {install}'
        p = fc_proc.run(["/bin/sh", "-c", line], timeout=limit) if limit else subprocess.run(line, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        said = "\n".join(l.strip() for l in ((p.stdout or "") + (p.stderr or "")).splitlines() if l.strip())
    else:  # interactive with a terminal: the installer keeps the terminal
        subprocess.run(install, shell=True)
    ok, detail = fc_steps.check(row, checkout)
    again = f"by hand: {hand}" if hand == install else f"try again with {hand}"  # inside setup itself, setup is no other way
    if ok:
        return "done", said if mode == "write" else ""
    if detail in fc_steps.REMEDY:
        return "manual", fc_steps.REMEDY[detail]
    if mode in ("run", "trust") and said:
        return "failed", f"{fc_steps.plain(said.splitlines()[-1])}; {again}"
    if mode != "write":
        return "failed", again
    return "failed", said or detail
