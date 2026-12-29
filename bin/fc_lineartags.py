"""Tickets, documents and projects that a text names, for a workspace that is signed in in the browser: Linear's server for agents shows each as a tag of
its own, where the ordinary API gives a link. `shown` gives the text as the ordinary API would, for every reader of compose's, and fc_linearedits
puts the tags back before a text is written, so that a person's mention stays one. A tag for a person or a picture stays as it is."""
import re, sys
import fc_lineardoor, fc_linearstore

KINDS = {"issue": ("Issue", "identifier"), "document": ("Document", "title"), "project": ("Project", "name")}  # tag -> (the tools' kind, what its link is titled with)
_VALUE = r"""\s*=\s*(?:"[^"]*"|'[^']*')"""
# code first: a tag in it is a person's own text
_PART = re.compile(r"^[ \t]*(?P<fence>```|~~~).*?(?:^[ \t]*(?P=fence)[ \t]*$|\Z)|`+[^`\n]*`+"
                   rf"|<(?P<tag>{'|'.join(KINDS)})\b(?P<says>(?:\s+[\w:-]+(?:{_VALUE})?)*)\s*(?:/>|>(?P<inside>[^\n]*?)</(?P=tag)>)", re.M | re.S)
_IDENTIFIER, _ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9]*-\d+"), re.compile(r"https://linear\.app/[^/\s]+/(?:issue/(?P<issue>[A-Za-z][A-Za-z0-9]*-\d+)|document|project)(?:/\S*)?")
_known = {}  # (workspace, kind, an id, identifier or address in small letters) -> (title, address), None for one Linear does not show

def _names(m):
    """(what to ask Linear for this tag's thing by, its title, its address), each None when the tag does not say it. Which attributes a tag has is to
    confirm with the real server, so its values are looked at and not their names."""
    said = [a or b for a, b in re.findall(r"""=\s*(?:"([^"]*)"|'([^']*)')""", m["says"])] + [(m["inside"] or "").strip()]
    first = lambda pattern: next((v for v in said if pattern.fullmatch(v)), None)
    address, id = first(_ADDRESS), first(fc_linearstore.UUID)
    ticket = m["tag"] == "issue" and (first(_IDENTIFIER) or address and _ADDRESS.fullmatch(address)["issue"]) or None
    return id or ticket or address, ticket, address

def _tags(text):
    return [m for m in _PART.finditer(text) if m["tag"]] if isinstance(text, str) and "<" in text else []

def learn(door, row):
    """A ticket's row holds what a tag for it needs: nothing is asked for one compose has read."""
    if row and row.get("identifier") and row.get("url"):
        for key in (row["id"], row["identifier"]):
            _known[door.holder, "Issue", key.lower()] = row["identifier"], row["url"]

def prepare(door, texts):
    """Ask, ten at once, for what the tags in `texts` stand for, as far as they do not say it."""
    lack = {}
    for text in texts:
        for m in _tags(text):
            kind, title = KINDS[m["tag"]]
            by, ticket, address = _names(m)
            if by is None:  # said aloud: a reader that finds no ticket in a text would act as if none were named
                said = ", ".join(re.findall(r"([\w:-]+)\s*=", m["says"])) or "nothing"
                raise RuntimeError(f"A text in Linear names a {m['tag']} in a form this compose cannot read (the tag says {said}). Update compose, or use a key meanwhile.")
            if not (ticket and address) and (door.holder, kind, by.lower()) not in _known:
                lack.setdefault((kind, title), {})[by.lower()] = by
    for (kind, title), ids in lack.items():
        for by, row in zip(ids.values(), door.entities(kind, list(ids.values()), {"id": True, title: True, "url": True})):
            if row and not (isinstance(row.get(title), str) and isinstance(row.get("url"), str)):
                raise fc_lineardoor.Changed
            _known[door.holder, kind, by.lower()] = row and (row[title], row["url"])
            if not row:
                print(f"Linear: a text names a {kind.lower()} this sign-in cannot see, or that is gone ({by})", file=sys.stderr)

def shown(door, text):
    """(`text` with links in the place of its tags, {link: the tag it stands for, None when it stands for more than one thing in the text})."""
    if not _tags(text):
        return text, {}
    prepare(door, [text])
    links = {}
    def link(m):
        if not m["tag"]:
            return m[0]
        by, ticket, address = _names(m)
        title, address = (ticket.upper(), address) if ticket and address else _known[door.holder, KINDS[m["tag"]][0], by.lower()] or (None, None)
        if not address:
            return m[0]
        out = "[" + re.sub(r"([\[\]\\])", r"\\\1", title) + f"]({address})"
        links[out] = m[0] if links.get(out, m[0]) == m[0] and out not in text else None
        return out
    return _PART.sub(link, text), links
