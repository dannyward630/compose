def line(name, row):
    a = row.get("answered")
    if a is None:
        return None
    ids = ", ".join(a.get("ids") or [])
    if a.get("stays"):
        return (f"event crew={name} wrote=directly  (a person wrote to {name} in its own terminal while its question waits. "
                f"It asked: '{a['question']}'. They wrote: '{a['reply']}'. "
                f"If that is the answer, record it for {ids} with compose decide, quoting their words; the question waits until then. "
                f"Do not send it to {name} again.)")
    asked = "It was stopped by:" if a.get("state") == "blocked" else "It asked:"
    out = (f"event crew={name} answered=directly  (a person answered {name} in its own terminal. "
           f"{asked} '{a['question']}'. They said: '{a['reply']}'. "
           f"{name} has the answer and goes on: do not send it again and do not ask them again. "
           f"If their words do not answer it, the question is still open.")
    if a.get("ids"):
        out += f" If they do, record it for {ids} with compose decide, quoting their words."
    return out + ")"


def news(rows):
    answered = {r["answered"].get("to") for r in rows if r.get("answered") and not r["answered"].get("stays")}
    return [r for r in rows if r["at"] not in answered or r["state"] not in ("needs-user", "blocked")]
