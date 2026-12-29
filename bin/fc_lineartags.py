"""Tickets, documents and projects that a text names, for a workspace that is signed in in the browser: Linear's server for agents shows each as a tag of
its own, where the ordinary API gives a link. `shown` gives the text as the ordinary API would, for every reader of compose's, and fc_linearedits
puts the tags back before a text is written, so that a person's mention stays one. A tag for a person or a picture stays as it is."""
import re, sys
import fc_lineardoor, fc_linearstore

KINDS = {"issue": ("Issue", "identifier"), "document": ("Document", "title"), "project": ("Project", "name")}  # tag -> (the tools' kind, what its link is titled with)
_VALUE = r"""\s*=\s*(?:"[^"]*"|'[^']*')"""
_CODE = r"^[ \t]*(?P<fence>```|~~~).*?(?:^[ \t]*(?P=fence)[ \t]*$|\Z)|`+[^`\n]*`+"  # what is in it is a person's own text, and so is a tag after a backslash
_PART = re.compile(_CODE + rf"|(?<!\\)<(?P<tag>{'|'.join(KINDS)})\b(?P<says>(?:\s+[\w:-]+(?:{_VALUE})?)*)\s*(?:/>|>(?P<inside>[^\n]*?)</(?P=tag)>)", re.M | re.S)
_IDENTIFIER, _ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9]*-\d+"), re.compile(r"https://linear\.app/[^/\s]+/(?:issue/(?P<issue>[A-Za-z][A-Za-z0-9]*-\d+)|document|project)(?:/\S*)?")
_known = {}  # (workspace, kind, an id, identifier or address in small letters) -> (title, address), None for one Linear does not show

def _names(m):
    """(what to ask Linear for this tag's thing by, the best first, its title, its address), the last two None when the tag does not say them. Which
    attributes a tag has is to confirm with the real server, so its values are looked at and not their names: a UUID may be another thing's."""
    said = [a or b for a, b in re.findall(r"""=\s*(?:"([^"]*)"|'([^']*)')""", m["says"])] + [(m["inside"] or "").strip()]
    every = lambda pattern: [v for v in said if pattern.fullmatch(v)]
    address = next(iter(every(_ADDRESS)), None)
    ticket = m["tag"] == "issue" and (next(iter(every(_IDENTIFIER)), None) or address and _ADDRESS.fullmatch(address)["issue"]) or None
    return [by for by in (ticket, address, *every(fc_linearstore.UUID)) if by], ticket, address

def _is_tag(m):
    """Whether it is one of Linear's: one with no value in it is a word a person typed."""
    return bool(m["tag"]) and "=" in m["says"]

def _tags(text):
    return [m for m in _PART.finditer(text) if _is_tag(m)] if isinstance(text, str) and "<" in text else []

def learn(door, row):
    """A ticket's row holds what a tag for it needs: nothing is asked for one compose has read."""
    if row and row.get("identifier") and row.get("url"):
        for key in (row["id"], row["identifier"]):
            _known[door.holder, "Issue", key.lower()] = row["identifier"], row["url"]

def prepare(door, texts):
    """Ask, ten at once, for what the tags in `texts` stand for, as far as they do not say it."""
    open_ = []  # (the tools' kind, what is left to ask by)
    for m in (m for text in texts for m in _tags(text)):
        by, ticket, address = _names(m)
        if not by:  # said aloud: a reader that finds no ticket in a text would act as if none were named
            said = ", ".join(re.findall(r"([\w:-]+)\s*=", m["says"]))
            raise RuntimeError(f"A text in Linear names a {m['tag']} in a form this compose cannot read (the tag says {said}). Update compose, or use a key meanwhile.")
        if not (ticket and address):
            open_.append((KINDS[m["tag"]], by))
    while True:
        lack = {}
        for (kind, title), by in open_:
            for one in by:
                known = _known.get((door.holder, kind, one.lower()), "not asked")
                if known == "not asked":
                    lack.setdefault((kind, title), {})[one.lower()] = (one, one == by[-1])
                if known:
                    break
        if not lack:
            return
        for (kind, title), asked in lack.items():
            for (by, last), row in zip(asked.values(), door.entities(kind, [by for by, _ in asked.values()], {"id": True, title: True, "url": True})):
                if row and not (isinstance(row.get(title), str) and isinstance(row.get("url"), str)):
                    raise fc_lineardoor.Changed
                _known[door.holder, kind, by.lower()] = row and (row[title], row["url"])
                if not row and last:
                    print(f"Linear: a text names a {kind.lower()} this sign-in cannot see, or that is gone ({by})", file=sys.stderr)

def shown(door, text):
    """(`text` with links in the place of its tags, {link: the tag it stands for, None when different tags would become it})."""
    if not _tags(text):
        return text, {}
    prepare(door, [text])
    links = {}
    def link(m):
        if not _is_tag(m):
            return m[0]
        by, ticket, address = _names(m)
        kind = KINDS[m["tag"]][0]
        title, address = (ticket.upper(), address) if ticket and address else next((k for one in by if (k := _known.get((door.holder, kind, one.lower())))), (None, None))
        if not address:
            return m[0]
        out = "[" + re.sub(r"([\[\]\\])", r"\\\1", title) + f"]({address})"
        links[out] = m[0] if links.get(out, m[0]) == m[0] else None
        return out
    return _PART.sub(link, text), links

def tagged(text, links):
    """`text`, about to be written, with the tags of `links` in the place of their links, also of one that was a link before: both name the same
    thing. Code stays. The link itself comes back when it stands for None, as (None, link)."""
    if not links:
        return text, None
    parts, unclear = re.compile(_CODE + "|" + "|".join(map(re.escape, links)), re.M | re.S), []
    out = parts.sub(lambda m: links.get(m[0], m[0]) or unclear.append(m[0]) or m[0], text)
    return (None, unclear[0]) if unclear else (out, None)
