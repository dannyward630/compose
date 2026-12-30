"""A person's reply typed to a teammate that waits on a question, or a choice picked in its question box: the report log records it and the waiting item closes."""
import argparse
import json
import os
import sys
import time

import fc_ask
import fc_compactlog
import fc_core
import fc_transcript
import fc_waiting

NOTE = "answered in its own terminal"


def _last(path):
    rows = [line for line in path.read_text().splitlines() if line.strip()]
    return json.loads(rows[-1])


def answer(proj, name, pane, prompt):
    """True when the reply was recorded in the teammate's report log. Never raises."""
    try:
        text = (prompt or "").strip()
        if not text or text.startswith("/") or text.startswith(tuple(fc_transcript.MACHINE_PREFIXES)):
            return False
        path = proj / "results" / "crew" / f"{name}.status"
        last = _last(path)
        since = time.strftime(fc_compactlog.TIME_FORMAT, time.gmtime(fc_core.report_time(last["at"])))
        if fc_compactlog.was_typed(pane, text, since):
            return False
        words = fc_waiting._one_line(fc_core.scrub(text))
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        waits = last.get("state") in ("needs-user", "blocked") and not last.get("asked")
        if waits:
            ids = fc_ask.question_ids(last.get("message", "")) if last["state"] == "needs-user" else []
            fc_waiting.sync(proj, probe=False)
            row = {"at": now, "state": "working", "message": NOTE,
                   "answered": {"to": last["at"], "state": last["state"],
                                "question": fc_waiting._one_line(fc_core.scrub(last.get("message", ""))), "reply": words, "ids": ids}}
        else:
            held = [i for i in fc_waiting.open_items(proj) if i["kind"] == "answer" and i["key"].startswith(f"report:{name}:") and i.get("ids")]
            if not held:
                return False
            row = {**last, "at": now,
                   "answered": {"to": held[0]["key"][len(f"report:{name}:"):], "state": last.get("state"),
                                "question": fc_waiting._one_line(fc_core.scrub(held[0]["line"])), "reply": words, "ids": held[0]["ids"], "stays": True}}
        with path.open("a") as f:
            f.write(json.dumps(row) + "\n")
        if waits:
            fc_waiting.close_item(proj, f"report:{name}:{last['at']}", NOTE)
        return True
    except Exception:
        return False


def picked(proj, name, response):
    """True when the question box's picked choices were recorded in the teammate's report log. Never raises."""
    try:
        answers = response.get("answers")
        if not isinstance(answers, dict) or not answers:
            return False
        crew = proj / "results" / "crew" / f"{name}.json"
        agent = (json.loads(crew.read_text()).get("agent") if crew.exists() else "") or name
        if any(r.get("kind") == "keys" and r.get("agent") == agent for r in fc_compactlog.read(since=time.time() - 120)):
            return False
        questions = [q if isinstance(q, str) else q["question"] for q in response.get("questions") or []]
        question = fc_waiting._one_line(fc_core.scrub("; ".join(questions or answers)))
        words = fc_waiting._one_line(fc_core.scrub("; ".join(answers.values())))
        path = proj / "results" / "crew" / f"{name}.status"
        try:
            last = _last(path)
        except Exception:
            last = {"at": "", "state": "working"}
        row = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "state": "working", "message": NOTE,
               "answered": {"to": last["at"], "state": last.get("state"), "question": question, "reply": words, "ids": []}}
        with path.open("a") as f:
            f.write(json.dumps(row) + "\n")
        fc_waiting.close_item(proj, f"agent:{agent}", NOTE)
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
