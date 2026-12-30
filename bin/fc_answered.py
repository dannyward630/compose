"""A person's reply typed to a teammate that waits on a question, or a choice picked in its question box: the report log records it and the waiting item closes."""
import argparse
import contextlib
import io
import json
import os
import re
import sys
import time

import fc_ask
import fc_compactlog
import fc_config
import fc_core
import fc_transcript
import fc_waiting

NOTE = "answered in its own terminal"
SLASH_COMMAND = re.compile(r"/[\w:.-]+(\s|$)")  # `/compact`, not an answer that starts with a path
REPLY_MAX = 4000  # characters of a reply that are kept
KEYS_SECONDS = 20  # a box closes within moments of the keys that answer it: a pick later than this is a person's


def _last(path):
    rows = [line for line in path.read_text().splitlines() if line.strip()]
    return json.loads(rows[-1])


def _record(proj, name):
    """The teammate's crew record, {} when there is none."""
    path = proj / "results" / "crew" / f"{name}.json"
    return json.loads(path.read_text()) if path.exists() else {}


def _learn_secrets():
    """Load the workspace's keys, so that a reply holding one is scrubbed: the hooks run without the config. One that cannot be read stops nothing."""
    with contextlib.suppress(Exception, SystemExit), contextlib.redirect_stderr(io.StringIO()):
        fc_config.apply_config(move=False)


def _reply(text):
    """The person's words on one line; a cut says so, for the reader is told not to ask again."""
    text = " ".join(fc_core.scrub(text).split())
    return text if len(text) <= REPLY_MAX else text[:REPLY_MAX] + " [cut here: compose crew read shows the rest]"


def answer(proj, name, pane, prompt):
    """True when the reply was recorded in the teammate's report log. Never raises."""
    try:
        text = (prompt or "").strip()
        if not text or SLASH_COMMAND.match(text) or text.startswith(tuple(fc_transcript.MACHINE_PREFIXES)):
            return False
        record = _record(proj, name)
        # before the question is looked for: each prompt uses up its own entry, and one may have queued since before the question
        if fc_compactlog.take_typed((pane, record.get("agent") or name), text, record.get("started_at")):
            return False
        path = proj / "results" / "crew" / f"{name}.status"
        last = _last(path)
        prefix = f"report:{name}:"
        if last.get("state") in ("needs-user", "blocked") and not last.get("asked"):
            fc_waiting.sync(proj, probe=False)
            to, state, question = last["at"], last["state"], last.get("message", "")
            ids = fc_ask.question_ids(question) if state == "needs-user" else []
            row = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "state": "working", "message": NOTE}
        else:  # it reported again since it asked: the newest question that still waits, and its last report stands as it is
            held = [i for i in fc_waiting.open_items(proj) if i["kind"] == "answer" and i["key"].startswith(prefix) and i.get("ids")]
            if not held:
                return False
            item = max(held, key=lambda i: i["key"])
            to, state, question, ids, row = item["key"][len(prefix):], "needs-user", item["line"], item["ids"], last
        _learn_secrets()
        row = {**row, "answered": {"to": to, "state": state, "question": fc_waiting._one_line(fc_core.scrub(question)), "reply": _reply(text), "ids": ids}}
        with path.open("a") as f:
            f.write(json.dumps(row) + "\n")
        fc_waiting.close_item(proj, prefix + to, NOTE)
        fc_ask.answered_directly(proj, question, record.get("reports_to", ""), ids)
        return True
    except Exception:
        return False


def picked(proj, name, response):
    """True when the question box's picked choices were recorded in the teammate's report log. Never raises."""
    try:
        answers = response.get("answers")
        if not isinstance(answers, dict) or not answers:
            return False
        record = _record(proj, name)
        agent = record.get("agent") or name
        if any(r.get("kind") == "keys" and r.get("agent") == agent for r in fc_compactlog.read(since=time.time() - KEYS_SECONDS)):
            return False
        _learn_secrets()
        questions = [q if isinstance(q, str) else q["question"] for q in response.get("questions") or []]
        question = fc_waiting._one_line(fc_core.scrub("; ".join(questions or answers)))
        path = proj / "results" / "crew" / f"{name}.status"
        try:
            last = _last(path)
        except Exception:
            last = {"at": "", "state": "working"}
        ids = fc_ask.question_ids(last.get("message", "")) if last.get("state") == "needs-user" else []
        row = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "state": "working", "message": NOTE,
               "answered": {"to": last["at"], "state": last.get("state"), "question": question, "reply": _reply("; ".join(answers.values())), "ids": ids}}
        with path.open("a") as f:
            f.write(json.dumps(row) + "\n")
        fc_waiting.close_item(proj, f"agent:{agent}", NOTE)
        fc_waiting.close_item(proj, f"report:{name}:{last['at']}", NOTE)
        fc_ask.answered_directly(proj, last.get("message", ""), record.get("reports_to", ""), ids)
        return True
    except Exception:
        return False


def hook(ev):
    """A teammate's prompt hook and the pi extension: record the prompt as a reply when a question of this teammate waits, and a choice picked in its question box as an answer. Never raises."""
    try:
        env = os.environ
        if not (env.get("COMPOSE_TEAMMATE") and env.get("COMPOSE_PROJECT") and env.get("COMPOSE_REPO")):
            return
        if env.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk"):
            return
        if ev.get("hook_event_name") == "PostToolUse" and ev.get("tool_name") == "AskUserQuestion":
            proj = fc_core.project_dir(argparse.Namespace(repo=env["COMPOSE_REPO"], project=env["COMPOSE_PROJECT"]))
            picked(proj, env["COMPOSE_TEAMMATE"], ev.get("tool_response") or {})
        elif ev.get("hook_event_name") == "UserPromptSubmit" and isinstance(ev.get("prompt"), str):
            pane = fc_core.session_id()
            if not pane:
                return
            proj = fc_core.project_dir(argparse.Namespace(repo=env["COMPOSE_REPO"], project=env["COMPOSE_PROJECT"]))
            answer(proj, env["COMPOSE_TEAMMATE"], pane, ev["prompt"])
    except (Exception, SystemExit):
        return


if __name__ == "__main__":
    try:
        hook(json.load(sys.stdin))
    except (Exception, SystemExit):
        pass
    sys.exit(0)
