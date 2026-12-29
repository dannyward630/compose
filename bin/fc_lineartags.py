"""Tickets, documents and projects that a text names, for a workspace that is signed in in the browser: Linear's server for agents shows each as a tag,
`<issue id="UUID" label="ENG-3" href="its address" />`, where the ordinary API gives a link. `shown` gives the text as the ordinary API would, for every
reader of compose's, and fc_linearedits puts the tags back before a text is written, so that a person's mention stays one. A tag for a person or a
picture stays as it is, and so does a link as Linear writes it, `[title](<address>)`: the readers know that form from the ordinary API."""
import html, re

_VALUE = r"""\s*=\s*(?:"[^"]*"|'[^']*')"""
_TAG = rf"(?<!\\)<(?P<tag>issue|document|project)\b(?P<says>(?:\s+[\w:-]+(?:{_VALUE})?)*)\s*(?:(?P<closed>/>)|>[^\n]*?</(?P=tag)>)"
_SPAN = r"(?<!`)(?P<ticks>`+)(?!`)[^\n]*?(?<!`)(?P=ticks)(?!`)"  # code inside a line
_FENCE = re.compile(r"(?:[ \t]|>)*(`{3,}|~{3,})([^\n]*)")
_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d+[.)])[ \t]")

def _pieces(text):
    """[(whether these lines are code, the lines)]: fenced, also in a quotation, or indented after an empty line and not below a list's item."""
    out, fence, listed, blank, code = [], None, False, True, False
    for line in text.splitlines(keepends=True):
        mark = _FENCE.match(line)
        if fence:
            code = True
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = None
        elif mark and not (mark[1][0] == "`" and "`" in mark[2]):
            fence, code = mark[1], True
        else:
            code = bool(line.strip()) and not listed and (blank or code) and bool(re.match(r"(?: {4}|\t)", line))
            if line.strip() and (item := bool(_ITEM.match(line)) or not re.match(r"[ \t]", line)) and not code:
                listed = item and bool(_ITEM.match(line))
        blank = not line.strip()
        if out and out[-1][0] == code:
            out[-1][1].append(line)
        else:
            out.append((code, [line]))
    return [(code, "".join(lines)) for code, lines in out]

def _outside(text, pattern, change):
    """`text` with change(match) for each match of `pattern` that is not in code: what is there is a person's own text, and so is a tag after a backslash."""
    parts = re.compile(f"{_SPAN}|{pattern}")
    return "".join(piece if code else parts.sub(lambda m: m[0] if m["ticks"] else change(m), piece) for code, piece in _pieces(text))

def shown(text):
    """(`text` with links in the place of its tags, {link: the tag it stands for}). A link has None when different tags would become it, and the key None
    is there when the tags cannot be put back as they were."""
    links = {}
    def link(m):
        if "=" not in m["says"]:  # a word a person typed
            return m[0]
        has = {name: html.unescape(a or b) for name, a, b in re.findall(r"""([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""", m["says"])}
        label, address = has.get("label"), has.get("href")
        if not m["closed"] or not label or address and not re.fullmatch(r"https?://[^\s()<>]+", address):  # said aloud: a reader that finds no ticket in a text would act as if none were named
            raise RuntimeError(f"A text in Linear names a {m['tag']} in a form this compose cannot read (the tag says {', '.join(has)}). Update compose, or use a key meanwhile.")
        out = "[" + re.sub(r"([\[\]\\])", r"\\\1", label) + f"]({address})" if address else label
        links[out] = m[0] if links.get(out, m[0]) == m[0] else None
        return out
    if not isinstance(text, str) or "<" not in text:
        return text, links
    out = _outside(text, _TAG, link)
    if tagged(out, links)[0] != tagged(text, links)[0]:
        links[None] = None
    return out, links

def tagged(text, links):
    """(`text`, about to be written, with the tags of `links` in the place of their links, [the links that stand for None]). A link that was one before
    becomes the tag too: both name the same thing. Code stays."""
    unclear, known = [], sorted((link for link in links if link), key=len, reverse=True)
    if not known:
        return text, unclear
    whole = lambda link: re.escape(link) if link.startswith("[") else rf"(?<![\w/-]){re.escape(link)}(?![\w-])"
    pattern = r"(?P<keep><[\w-]+(?:\s[^<>]*)?>)|(?<!\\)(?:" + "|".join(map(whole, known)) + ")"  # a tag that is there names its thing itself
    return _outside(text, pattern, lambda m: m[0] if m["keep"] else links[m[0]] or unclear.append(m[0]) or m[0]), unclear
