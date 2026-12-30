"""The engineering manager's seat: who holds each project and the factory, what a takeover carries and whom it tells, and the lines
`compose status` leads with so a session that is not the manager finds the one that is.
fc_herdr keeps the record of one project (results/manager.json); a session is one manager, so a takeover moves everything the
old session held in the repo, and tells it, instead of leaving two half managers."""
import contextlib, json, os, sys, time
from pathlib import Path
import fc_choice, fc_core, fc_harness, fc_herdr, fc_fleet, fc_factorystate, fc_compactlog, fc_hooks

TOLD = ("compose: the engineering manager session in {where} {new} took over {what} at {at}. You no longer manage {them}: the hook "
        "parks no watch for {them} any more. Start no teammate there again, and drop any question you "
        "still have open about {them}: ask the product owner nothing more about {them}, and mention the move to them at most once, as a "
        "statement. Its teammates now report to {new}. Anything else you manage stays yours. If the product owner wants {them} back they "
        "will say so; then run the same command with --takeover.")

def tell(pane, text, other=None):
    """Prompt the session in pane `pane`, of the herdr session `other` when it is not in this one; whether herdr took it (a pane at a
    question dialog refuses, and the session's watch says it too)."""
    if not other:
        return fc_fleet.prompt(pane, text)[1] is None
    told = fc_herdr.herdr_in(other, "agent", "prompt", pane, text) is not None
    if told:
        with contextlib.suppress(OSError):
            fc_compactlog.typed(pane, text)  # as fc_herdr logs its own: the compactor must not take it for the product owner's
    return told

def names(rec, pane, other=None):
    """Whether a manager record names pane `pane` of this herdr session, or of the herdr session `other`: each numbers its panes from w1:p1."""
    return rec.get("session") == pane and fc_herdr.herdr_elsewhere(rec) == other

def held_by(repo, pane, other=None):
    """The project directories of this repository whose manager record `names` pane `pane`."""
    return [proj for _, (_, proj) in sorted(fc_core.all_projects(Path(repo)).items()) if names(fc_fleet.manager_record(proj), pane, other)]

def name_unnamed(repo, pane, other):
    """After a takeover from pane `pane` of the herdr session `other`: write that name into the records of the same pane that name no herdr
    session, the factory's seat too, so they move with the rest. Only when no other running session has a live agent in a pane of that number:
    the record could be that one's."""
    unnamed = [p for _, p in fc_core.all_projects(Path(repo)).values() if (rec := fc_fleet.manager_record(p)).get("session") == pane and not rec.get("herdr")]
    seat = {"session": pane, "herdr": None}
    if not (unnamed or factory_seat(fc_factorystate.load_state(repo)) == seat) or not fc_herdr.herdr_only_in(other, pane):
        return
    for p in unnamed:
        with fc_herdr.herdr_manager_lock(p):
            if names(rec := fc_fleet.manager_record(p), pane):
                fc_core.atomic_write(p / "results" / "manager.json", json.dumps({**rec, "herdr": other}))
    with fc_factorystate.edit(repo) as state:
        if factory_seat(state) == seat:
            state["manager_herdr"] = other

def started_in(proj, pane):
    """The names of the teammates in project directory `proj` whose crew record says pane `pane` started them."""
    names = []
    for rec in sorted((Path(proj) / "results" / "crew").glob("*.json")):
        try:
            data = json.loads(rec.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("started_by") == pane and isinstance(data.get("name"), str) and data["name"]:
            names.append(data["name"])
    return names

def manager_projects(repo, pane):
    """The project directories pane `pane` manages, sorted by project name: the ones whose manager record names it, and the ones
    where a teammate it started is still live (a manager that has not run `compose manage` yet still owns the teammates it started)."""
    held = set(held_by(repo, pane))
    started = {proj: started_in(proj, pane) for _, (_, proj) in fc_core.all_projects(Path(repo)).items() if proj not in held}
    started = {proj: crew for proj, crew in started.items() if crew and fc_fleet.manager_record(proj).get("session") != pane}  # one it does name is of another herdr session
    if started:
        live = {a.get("name") for a in fc_fleet.live_agents()}
        held.update(proj for proj, crew in started.items() if live.intersection(crew))
    return sorted(held, key=lambda proj: Path(proj).name)

def factory_seat(state):
    """The factory's manager seat in the shape of a project's record."""
    return {"session": state["manager_pane"], "herdr": state["manager_herdr"]}

def sit(state):
    """Give the factory's seat in `state` to this session, with its manager id, and then its conversation too, by which factory_claim knows it again."""
    own, mine = fc_choice.claimed().get("id"), fc_harness.conversations()
    state.update(manager_pane=fc_core.session_id(), manager_herdr=fc_herdr.herdr_name() if fc_herdr.herdr_env() else None, manager_id=own,
                 manager_conversation=dict(zip(("agent", "value"), *mine.items())) if own and len(mine) == 1 else None)

def holds_factory(repo, pane):
    """Whether pane `pane` holds the factory's manager seat."""
    return names(factory_seat(fc_factorystate.load_state(repo)), pane)

def is_manager(repo, pane):
    """Whether pane `pane` (None when the session is in no pane) is an engineering manager session."""
    return pane is not None and bool(manager_projects(repo, pane) or holds_factory(repo, pane))

def manager_handoff(repo, pane):
    """Where the manager session in pane `pane` writes the handoff its next window starts from, beside the repository's link file."""
    return fc_core.repo_link(repo).with_name(f"manager-{fc_compactlog.safe(pane)}-handoff.md")

def watcher(pane):
    """The name under which the watches of the manager session in pane `pane` keep what they last saw (fc_watch.watch_key)."""
    return f"manager-{fc_compactlog.safe(pane)}"

def take_factory(repo, old, other=None):
    """Move the factory's manager seat from pane `old` (of the herdr session `other`) to this session; whether `old` held it."""
    if not names(factory_seat(fc_factorystate.load_state(repo)), old, other):
        return False
    with fc_factorystate.edit(repo) as state:
        if held := names(factory_seat(state), old, other):  # else another session took it meanwhile
            sit(state)
    return held

def follow(repo, conversation=None):
    """Move the seat after a manager that was started again: its terminal was opened with the same id and goes on with the same conversation in a new
    pane, and the one its records name is gone. Every project of the repository moves as by a claim, with the factory's seat and what is kept by pane:
    the handoff, and what its watches last saw, so that nothing reported meanwhile is lost. Every pane compose opens inherits the id, an implementer's
    and a plain shell too, so the conversation has to be known on both sides and the same, and herdr has to list an agent here and none in the old
    pane. `conversation` is {program: id} from a hook's input. It is silent, and never a reason for a hook or command to fail."""
    pane, own = fc_core.session_id(), fc_choice.claimed().get("id")
    if not own or not pane or os.environ.get("COMPOSE_ROLE") or not fc_herdr.herdr_env():
        return
    try:
        repo, mine = fc_core.main_checkout(Path(repo)), conversation or fc_harness.conversations()
        def left(rec):
            held = rec.get("conversation")
            return (rec.get("id") == own and rec.get("session") not in (None, pane) and rec.get("herdr") == fc_herdr.herdr_name()
                    and isinstance(held, dict) and bool(held.get("value")) and (not mine or mine.get(held.get("agent")) == held["value"]))
        def factory(state):
            return {**factory_seat(state), "id": state["manager_id"], "conversation": state["manager_conversation"]}
        held = {p: rec for _, p in fc_core.all_projects(repo, {}).values() if left(rec := fc_fleet.manager_record(p))}
        seat = factory(fc_factorystate.load_state(repo))
        if not (held or left(seat)):
            return
        live = {a.get("pane_id") for a in fc_herdr.herdr("agent", "list", timeout=5)["agents"]}
        if pane not in live or all(rec["session"] in live for rec in (*held.values(), *([seat] if left(seat) else ()))):
            return
        if not mine:  # a program that names its conversation to no command, as pi: herdr may know it
            said = fc_herdr.herdr_conversation()["conversation"]
            mine = {said["agent"]: said["value"]}
        def carry(at, old):
            """Before the seat moves, so that a move cut short is made whole by the next one."""
            with contextlib.suppress(OSError):  # there may be none
                if not at(pane).exists() or at(pane).stat().st_mtime < at(old).stat().st_mtime:
                    os.replace(at(old), at(pane))
        moved = []
        for p, rec in held.items():
            if rec["session"] not in live and left(rec):
                for kept in ("json", "base"):
                    carry(lambda at: p / "results" / f"watch-{watcher(at)}.{kept}", rec["session"])
                carry(lambda at: manager_handoff(repo, at), rec["session"])
                if fc_fleet.manager_claim(p, gone=rec):
                    moved.append(p)
        if seat["session"] not in live and left(seat):
            with fc_factorystate.edit(repo) as state:
                if factory(state) == seat:  # else another session took it meanwhile
                    carry(lambda at: fc_factorystate.state_path(repo).with_name(f"factory-watch-{watcher(at)}.json"), seat["session"])
                    carry(lambda at: manager_handoff(repo, at), seat["session"])
                    sit(state)
                    state["manager_conversation"] = seat["conversation"]
        for p in moved:  # last: the host is asked again, and what it answers changes nothing above
            fc_fleet.name_manager(p)
    except (Exception, SystemExit):
        pass

HOOKS = ("guard", "skillcheck", "reenter", "rewake", "compactor")  # what hooks run, and what those start: they run in any agent's session, asked for or not

def note_conversation(cmd, repo):
    """Bring the conversation in the record of every project this pane manages up to date: after a `/clear` and `/compose`, the manager's
    next compose command, whichever it is, names its new one. Only a conversation that loaded the compose skill (fc_hooks.loaded_skill)
    is taken for the manager here: another agent in its pane may look with compose. One whose program keeps no such record (pi, Grok) is
    named by a claim alone. A manager that was started again in this pane gets its seat first (follow). Never from a hook, a teammate, or another herdr session's pane of the same id, and never a reason for the command to fail."""
    if cmd in HOOKS or os.environ.get("COMPOSE_ROLE") or not fc_herdr.herdr_env():
        return
    follow(repo)
    try:
        mine = [{"agent": k, "value": v} for k, v in fc_harness.conversations().items() if fc_hooks.loaded_skill(v)]
        if not mine:
            return
        held = {p: fc_fleet.manager_record(p) for _, p in fc_core.all_projects(Path(repo), {}).values()}  # a damaged project stops no other's
        old = {p: rec for p, rec in held.items() if isinstance(rec, dict) and rec.get("session") == fc_core.session_id()
               and rec.get("herdr") == fc_herdr.herdr_name() and rec.get("conversation") not in mine}
        if old and (said := fc_herdr.herdr_conversation()) and said["conversation"] in mine:
            for p, rec in old.items():
                with fc_herdr.herdr_manager_lock(p):
                    if fc_fleet.manager_record(p) == rec:  # else a claim moved it meanwhile
                        fc_herdr.herdr_manager_write(p, {**rec, **fc_choice.claimed(rec), **said}, backfill=True)
    except (Exception, SystemExit):
        pass

def here(other):
    """This session's pane as a message to the herdr session `other` names it; None for one to this same herdr session."""
    return fc_core.session_id() + (f" of the herdr session {fc_herdr.herdr_name()}" if other and fc_herdr.herdr_env() else "")

def claim(proj, takeover=False, repo=None, hook=False):
    """Claim the project for this session (fc_herdr.herdr_manager_claim) and label its pane `manager: <slug>`. A takeover from a live session
    moves every other project of the repository that session held and the factory's seat too, relabels both panes, and prompts the old
    session to stop what it ran; the words go to stderr, so a `watch` keeps printing event lines only."""
    proj = Path(proj)
    got = fc_fleet.manager_claim(proj, takeover, hook)
    if got is None:
        return
    old = got["from"]
    if not old:
        fc_fleet.name_manager(proj)
        return
    repo = Path(repo) if repo else proj.parent.parent
    was = fc_fleet.manager_record(proj).get("from") or {"session": old}
    other = fc_herdr.herdr_elsewhere(was)
    if other:
        name_unnamed(repo, old, other)
    moved = [proj, *[p for p in held_by(repo, old, other) if p != proj]]
    for p in moved[1:]:
        fc_fleet.manager_claim(p, True)
    for p in moved:
        fc_fleet.unname_manager(p.name)  # off the old pane's label (and off ours, for the name below to put it back once)
        fc_fleet.name_manager(p)
    factory = take_factory(repo, old, other)
    what = ", ".join(p.name for p in moved) + (" and the factory" if factory else "")
    told = tell(old, TOLD.format(where=fc_fleet.pane_word(), new=here(other), what=what, at=fc_fleet.manager_record(proj).get("since", "?"), them="them" if len(moved) > 1 or factory else "it"), other)
    print(f"took over {what} from the engineering manager session in {fc_fleet.owner_pane(was)}; "
          + ("it was told to stop." if told else f"it could not be prompted ({'that herdr session did not take it' if other else 'its pane is busy'}); its watch and its next compose command tell it."), file=sys.stderr)

HANDOVER = 15  # seconds after a claim in which the watch of the session that lost the project may still be ending

def just_claimed(proj):
    """Whether the project's manager record is so new that the old manager's parked watch may not have seen it yet."""
    try:
        return 0 <= time.time() - fc_core.report_time(fc_fleet.manager_record(proj)["since"]) < HANDOVER
    except (KeyError, TypeError, ValueError):
        return False

def factory_claim(repo, takeover=False):
    """The factory's manager seat (`factory.json` manager_pane) goes to the session that watches it, as one session per project does. Another
    session's live pane refuses unless `takeover`, which prompts that session to stop; a session outside herdr only records its pane."""
    mine = fc_core.session_id()
    seat = factory_seat(fc_factorystate.load_state(repo))
    old, other = seat["session"], fc_herdr.herdr_elsewhere(seat)
    if not mine:
        return
    if names(seat, mine):
        held = fc_factorystate.load_state(repo)
        named = fc_choice.claimed().get("id") not in (None, held["manager_id"]) or not fc_choice.same_conversation(held["manager_conversation"])  # the last: a new session in the pane
        if named or (fc_herdr.herdr_env() and not other and not seat["herdr"]):  # a seat taken before it named the herdr session, or this manager's id, gets it
            with fc_factorystate.edit(repo) as disk:
                if factory_seat(disk) == seat:
                    sit(disk)
        return
    live = bool(old) and fc_fleet.inside() and not os.environ.get("COMPOSE_ROLE") and fc_fleet.owner_live(seat) is not False
    if live and not takeover:
        sys.exit(f"the factory is watched by another engineering manager session ({fc_fleet.owner_pane(seat)}): two sessions both acting on its events would answer "
                 "the same offers twice. From here you may look (`compose factory status`). To watch it from this session instead, run the same command with --takeover.")
    with fc_factorystate.edit(repo) as disk:
        if judged := factory_seat(disk) == seat:
            sit(disk)
    if not judged:  # another session took the seat meanwhile
        return factory_claim(repo, takeover)
    if live:
        told = tell(old, TOLD.format(where=fc_fleet.pane_word(), new=here(other), what="the factory", at=fc_core.now(), them="it"), other)
        print(f"took over the factory from the engineering manager session in {fc_fleet.owner_pane(seat)}; " + ("it was told to stop." if told else "it could not be prompted."), file=sys.stderr)

def owner_lines(proj, watching=False):
    """The line a session gets about a project it does not hold. A parked `watch` (`watching`) of a session that lost the project gets
    `owner=taken` once and ends; `watch --now` says `owner=taken` to the session the record says lost it, else `owner=other` to a viewer
    while the holder's pane lives. [] for a crew teammate, the holder itself, and a project nobody holds."""
    mine, rec = fc_core.session_id(), fc_fleet.manager_record(proj)
    holder = rec.get("session")
    if os.environ.get("COMPOSE_ROLE") or not mine or not holder or names(rec, mine):
        return []
    at = f"pane={holder}" + (f" herdr={other}" if (other := fc_herdr.herdr_elsewhere(rec)) else "")
    if watching or names(rec.get("from") or {}, mine):
        return [f"event owner=taken project={Path(proj).name} {at} since={rec.get('since')!r}  (another engineering manager session took this project over "
                f"from this one: the hook parks no watch for it any more; start no teammate there, drop any open question about it, and ask the product owner "
                f"nothing more about it; `compose status` shows where the manager is)"]
    if fc_fleet.owner_live(rec) is not False:
        return [f"event owner=other {at} since={rec.get('since')!r}  (another engineering manager session drives this project: look "
                f"here, do not start teammates or a watch; --takeover on `crew start` or `watch` moves it to this session)"]
    return []

def where(pane, agents, labels):
    """Where pane `pane` is, from the agent list (None when herdr could not say): its state, workspace, the session's title and the pane's label."""
    a = (agents or {}).get(pane)
    if agents is None:
        return f"{fc_fleet.pane_word()} {pane}"
    if a is None:
        return f"{fc_fleet.pane_word()} {pane} (gone: the next crew start or watch from any session replaces it)"
    title, label = a.get("terminal_title_stripped") or "", labels.get(pane) or ""
    return f"{fc_fleet.pane_word()} {pane} ({a.get('agent_status', 'live')}, workspace {a.get('workspace_id')}{', ' + repr(title) if title else ''}{', labelled ' + repr(label) if label else ''})"

def panes():
    """({pane id: agent entry}, {pane id: label}) from herdr; the first is None when herdr could not say."""
    listed = fc_fleet.agent_list()
    labels = fc_fleet.manager_panes()
    return (None if listed is None else {a.get("pane_id"): a for a in listed.get("agents", [])}), labels

def seat_lines(repo, projects):
    """What `status` leads with: one line per manager session (where its pane is and what it runs), then, for a session that is not
    one of them, the line saying so and how to reach or replace the manager. Nothing outside herdr unless a record exists."""
    held, mine = {}, fc_core.session_id() if not os.environ.get("COMPOSE_ROLE") else None
    for proj in projects:
        rec = fc_fleet.manager_record(proj)
        held.setdefault((rec.get("session"), fc_herdr.herdr_elsewhere(rec)), []).append(Path(proj).name)
    seat = factory_seat(fc_factorystate.load_state(repo))
    if seat["session"]:
        held.setdefault((seat["session"], fc_herdr.herdr_elsewhere(seat)), []).append("the factory")
    free = held.pop((None, None), [])
    if not held and not (free and fc_fleet.inside()):
        return []
    agents, labels = panes()
    out = [f"engineering manager  {fc_fleet.owner_pane({'session': p, 'herdr': other}) if other else where(p, agents, labels)} runs {', '.join(what)}"
           + ("  <- this session" if p == mine and not other else "") for (p, other), what in held.items()]
    if free:
        out.append(f"engineering manager  none yet for {', '.join(free)}: the first crew start or continuous watch from a manager session claims it")
    if mine and (mine, None) not in held and held:
        out.append(f"this session is {fc_fleet.pane_word()} {mine} and runs nothing here: ask the manager's pane above, or take over with --takeover on `crew start` or `watch` "
                   "(it moves everything that session runs, the factory too)")
    return out

def project_line(proj, agents):
    """The one status line under a project that says which session manages it; "" when none does and herdr is not in use."""
    rec = fc_fleet.manager_record(proj)
    pane = rec.get("session")
    if not pane:
        return "  manager  none yet" if fc_fleet.inside() else ""
    if fc_herdr.herdr_elsewhere(rec):
        return f"  manager  {fc_fleet.owner_pane(rec)}"
    state = " (this session)" if pane == fc_core.session_id() else "" if agents is None else " (live)" if pane in agents else " (gone)"
    return f"  manager  {fc_fleet.pane_word()} {pane}{state}"
