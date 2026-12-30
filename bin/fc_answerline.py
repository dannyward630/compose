def line(name, row):
    """The line the team lead reads for a row a person's answer made, None for any other row."""
    a = row.get("answered")
    if a is None:
        return None
    ids = ", ".join(a.get("ids") or [])
    asked = "It was stopped by:" if a.get("state") == "blocked" else "It asked:"
    out = (f"event crew={name} answered=directly  (a person answered {name} in its own terminal. "
           f"{asked} '{a['question']}'. They said: '{a['reply']}'. "
           f"{name} has the answer and goes on: do not send it again and do not ask them again. "
           f"If their words do not answer it, the question is still open but off the waiting list: {name} has to ask it again.")
    if a.get("ids"):
        out += f" If they do, record it for {ids} with compose decide, quoting their words."
    return out + ")"


def news(rows):
    """The rows without the questions answered in them: the answer's line quotes its question."""
    answered = {r["answered"].get("to") for r in rows if r.get("answered")}
    return [r for r in rows if r["at"] not in answered or r["state"] not in ("needs-user", "blocked")]


def latest(rows, told):
    """The teammate's own latest row, the latest row, and each answer past the first `told` rows: its question is closed, so nothing else
    holds the person's words."""
    own = max((i for i, r in enumerate(rows) if not r.get("answered")), default=0)
    return [r for i, r in enumerate(rows) if i in (own, len(rows) - 1) or i >= told and r.get("answered")]
