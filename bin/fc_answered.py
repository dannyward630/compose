"""A person's reply typed to a teammate that waits on a question: its report log records it and the waiting item closes."""
import json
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
                   "answered": {"to": last["at"], "state": last["state"], "question": last.get("message", ""), "reply": words, "ids": ids}}
        else:
            held = [i for i in fc_waiting.open_items(proj) if i["kind"] == "answer" and i["key"].startswith(f"report:{name}:") and i.get("ids")]
            if not held:
                return False
            row = {**last, "at": now,
                   "answered": {"to": last["at"], "state": last.get("state"), "question": last.get("message", ""), "reply": words, "ids": held[0]["ids"], "stays": True}}
        with path.open("a") as f:
            f.write(json.dumps(row) + "\n")
        if waits:
            fc_waiting.close_item(proj, f"report:{name}:{last['at']}", NOTE)
        return True
    except Exception:
        return False
