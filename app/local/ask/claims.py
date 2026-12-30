"""The sentences of an answer, what each one cites, and what can be checked without a model.

split_claims is copied from Bookhound's agent/nodes.py (Apache License 2.0, see app/local/ask/__init__.py). Changed
here: a sentence of fewer than four words is a claim too when it has a citation or a number, and one that is not
checked is counted, so that what the page says about the check is true.
"""
from __future__ import annotations

import re

from app.local.gate import find_standing_claim

FENCE = re.compile(r"^[ \t]*```[^\n]*\n(.*?)(?:^[ \t]*```[ \t]*$|\Z)", re.M | re.S)
MATH = re.compile(r"\s*(?:\$\$(.+?)\$\$|\\\[(.+?)\\\])", re.S)  # a formula on lines of its own
RULE = re.compile(r"\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*")
MARKER = "NOT_FOUND"           # what the writing prompt asks for when the passages do not answer
_NOTHING = re.compile(rf"[\s`'\"*]*{MARKER}[\s`'\"*.]*")
# A part that was not found: a sentence or a line that is only a label and the word.
_PART = re.compile(rf"(?:^|(?<=[.!?\]])[ \t]+|\n)[ \t]*(?:[-*+]\s+|\d+[.)]\s+)?(?P<label>[^.!?\n]{{0,200}}?[:\u2013\u2014-]\s*)?[`'\"*]*{MARKER}[`'\"*]*\.?[ \t]*(?=\n|$)")
_END = re.compile(r"[.!?][)\"'*]*(?:\s*\[[\d,\s]+\])*(?=\s|$)")


_OF_THE_PASSAGES = re.compile(r"\bpassages?\b(?: \[?\d+\]?)?|\b(?:provided|given) (?:data|context|sources?|text|documents?|information)\b", re.I)

_HAVE_NOT = re.compile(r"\b(?:do(?:es)? not|don't|doesn't|did not|no|none|cannot|lacks?|without)\b", re.I)


def found_nothing(reply: str) -> bool:
    """Whether the writer says that the passages have no answer: with the word it was given for that and nothing else (an answer may well be about the
    word itself, for example a status code of that name), or by going through the passages one by one and telling what each does not have. A person
    has never heard of passages."""
    if _NOTHING.fullmatch(reply) is not None:
        return True
    said = [x for x in _END.split(FENCE.sub("", reply)) if len(x.split()) > 3]
    return len(said) > 0 and _OF_THE_PASSAGES.search(said[0]) is not None and _HAVE_NOT.search(said[0]) is not None and sum(_OF_THE_PASSAGES.search(x) is not None for x in said) * 2 >= len(said)


def without_marker(reply: str, *, a_subject: bool) -> tuple[str, list[str]]:
    """(the answer, the labels of the parts it says were not found). `a_subject`: the passages have the word themselves,
    so in an answer it is a word like any other."""
    if a_subject or MARKER not in reply:
        return reply.strip(), []
    labels = [re.sub(r"^(?:for|about|on)\s+", "", (m["label"] or "").strip(" \t:-*\u2013\u2014"), flags=re.I) for m in _PART.finditer(reply)]
    return re.sub(r"\n{3,}", "\n\n", _PART.sub("", reply)).strip(), [x for x in labels if x]


def no_marker(reply: str, *, a_subject: bool) -> str:
    """The word that is ours alone, wherever it is left: "NOT_FOUND: 2" once stood under an answer."""
    if a_subject or MARKER not in reply:
        return reply
    return re.sub(r"\n{3,}", "\n\n", re.sub(rf"[ \t`'\"*(-]*\b{MARKER}\b[ \t`'\"*]*:?[ \t\d,]*(?:and \d+)?[)`'\"*]*\.?", "", reply)).strip()


_LAST = re.compile(rf"(?:^|\n)[ \t`'\"*-]*{MARKER}[ \t`'\"*]*:[ \t`'\"*]*(?P<parts>[^\n]+?)[ \t`'\"*.]*$")


def without_last_line(reply: str, *, a_subject: bool) -> tuple[str, list[int], list[str]]:
    """(the answer, the numbers and the names of the parts that the writer found nothing for). It is asked for numbers and
    now and then writes the part itself. Where the passages have the word, only numbers are taken for that line."""
    found = _LAST.search(reply.rstrip())
    if found is None or "[" in found["parts"]:
        return reply, [], []
    said = found["parts"]
    if re.fullmatch(r"[\d, ]+(?:and[ \d]+)?", said):
        return reply[: found.start()].rstrip(), [int(n) for n in re.findall(r"\d+", said)], []
    return (reply, [], []) if a_subject else (reply[: found.start()].rstrip(), [], [x.strip() for x in said.split(";") if x.strip()])


_LEADING = re.compile(r"((?:\[\d+(?:,\s*\d+)*\]\s*)+)(?=\S)([^\[\n]*?[.!?])(?=\s|$)")


def citations_last(reply: str) -> str:
    """Each citation after its sentence. A writer now and then puts all of them in front, and a citation after a full stop
    belongs to the sentence before it: every one would then be read with the wrong sentence."""
    if not re.match(r"\s*(?:[-*]\s+)?\[\d", reply):
        return reply
    return _LEADING.sub(lambda m: f"{m[2][:-1]} {m[1].strip()}{m[2][-1]}", reply)


_THEM = r"(?:the|these|my|your)?\s*(?:provided |given |available |cited )*(?:passages?|sources|documents|texts?|excerpts?)(?: provided| given| here)?"
_LACKING = re.compile(rf"(?:^|(?<=[.!?\]])[ \t]+|(?<=\n))(?:however, |but |unfortunately, )?{_THEM}\s+(?:do|does|did) not\s+(?:explicitly |directly |specifically )?"
                      r"(?:contain|mention|say|provide|specify|state|include|give|discuss|cover|address|describe)\b(?P<what>[^.!?\n]*)[.!?]?(?![ \t]*\[)", re.I)
_BY_THEM = re.compile(rf"(?:^|(?<=[.!?\]] )|(?<=\n))(?:according to|based on|as stated in|in) {_THEM},? (?P<first>\w)", re.I)
_ABOUT_WHAT = re.compile(r"^\s*(?:any |enough |the |specific |further |more )*(?:(?:information|details?|anything|data|answers?|mention)\s+(?:about|on|regarding|for|of|to)\s+|whether |that )?", re.I)


def without_passages(reply: str) -> tuple[str, list[str]]:
    """(the answer, what it says is missing). The passages are between the writer and us: a reader sees sources. A
    sentence that only says what they do not have is taken out, and what it names is told as not found."""
    missing = [w for m in _LACKING.finditer(reply) if (w := _ABOUT_WHAT.sub("", m["what"]).strip(" ,"))]
    reply = _BY_THEM.sub(lambda m: m["first"].upper(), _LACKING.sub("", reply))
    reply = reply.replace("\\$", "$")      # an amount, as it is read: no escape of a layout is kept
    return re.sub(r"\n{3,}", "\n\n", reply).strip(), missing


# ── as a person reads it (VOXSCRIBE_ONE_VOX) ─────────────────────────────────

_START = r"(?:^|(?<=[.!?][ \t])|(?<=\n)|(?<=^[-*][ \t]))"
_STOP = r"(?P<end>[.!?])(?=[ \t]+[A-Z\[\-*]|[ \t]*$)"
_REFS = r"(?P<refs>\[\d+(?:,\s*\d+)*\](?:(?:\s*,\s*|\s+and\s+|\s*)\[\d+(?:,\s*\d+)*\])*)"
_A_SOURCE = r"(?i:(?:the\s+)?(?:passage|source|result|page|document|excerpt)s?\s+)?"
_GIVEN = r"(?:the\s+)?(?:(?:provided|given|supplied|available)\s+(?:information|context|material|data|text|passages?|sources|documents)|(?:information|context|material|data|text)\s+(?:provided|given|supplied)(?:\s+(?:to me|here|above))?)"
_GIVEN_LACKS = re.compile(rf"{_START}(?:however,\s+|but\s+|unfortunately,\s+)?{_GIVEN}\s+(?:does|do|did)\s+not\b[^.!?\n]*[.!?]?(?![ \t]*\[)[ \t]*", re.I | re.M)
_BY_GIVEN = re.compile(rf"{_START}(?:according to|based on|from|as stated in|in|per)\s+{_GIVEN},?\s+(?P<first>\w)", re.I | re.M)
_IN_GIVEN = re.compile(rf"\s+(?:in|from|within)\s+{_GIVEN}\b|\b{_GIVEN}\b", re.I)
_REF_SAYS = re.compile(rf"{_START}{_A_SOURCE}{_REFS}\s+(?P<rest>[a-z][^\n]*?){_STOP}", re.M)
_BY_REF = re.compile(rf"{_START}(?:according to|as stated in|as noted in|as per|per|based on|in)\s+{_A_SOURCE}{_REFS},?\s+(?P<first>\w)(?P<rest>[^\n]*?){_STOP}", re.I | re.M)
_META = re.compile(
    r"^(?:(?:unfortunately|sorry|however|but|also|note|please note|overall|in short|in summary|to summari[sz]e|i hope this helps)\b[,: ]*)?(?:"
    r"i\s+(?:could\s+not|couldn't|cannot|can't|do\s+not|don't|did\s+not|didn't|was\s+not\s+able|wasn't\s+able|am\s+not\s+able|am\s+unable|have\s+no|have\s+not|haven't|found\s+no|found\s+nothing"
    r"|recommend|suggest|would|can|could|will)\b|i'(?:m\s+(?:not\s+able|unable|sorry|afraid)|d|ll)\b|(?:here|below)\s+(?:is|are)\b|let\s+me\s+know\b"
    r"|if\s+you(?:'d|\s+would|\s+want|\s+need|\s+like|\s+can|\s+tell|\s+give|\s+share)\b|you\s+(?:can|could|may|might|should|will\s+need\s+to|would\s+need\s+to)\s+(?:check|try|look|search|contact|call|visit|ask|tell|share|give|use|also)\b"
    r"|(?:please\s+)?(?:check|try|contact|call|visit|tell\s+me|share)\s|would\s+you\s+like\b|do\s+you\s+want\b|shall\s+i\b|want\s+me\s+to\b|for\s+(?:more|the\s+latest|up-to-date|current)\b"
    r"|there\s+(?:is|are|was|were)\s+no\s+(?:information|mention|details?|results?|data)\b|no\s+(?:information|results?|details?|mention)\s+(?:(?:was|were|is|are)\s+)?(?:found|available|given|provided)\b)", re.I)


def as_read(reply: str) -> str:
    """The answer as a person reads it: nothing about "the information provided", which is between the writer and us, and no number
    of a source as the subject of a sentence. "[1] says that it opens on Friday." becomes "One source says that it opens on Friday [1]."
    The words of a claim and what it cites stay as they were, so the check that follows reads the same claims."""
    reply = _BY_GIVEN.sub(lambda m: m["first"].upper(), _GIVEN_LACKS.sub("", reply))
    reply = _IN_GIVEN.sub(lambda m: " in what I found" if m.group(0)[:1].isspace() else "what I found", reply)
    reply = _BY_REF.sub(lambda m: f"{m['first'].upper()}{m['rest']} {' '.join(m['refs'].split())}{m['end']}", reply)
    reply = _REF_SAYS.sub(lambda m: f"{'The sources' if len(re.findall(r'[0-9]+', m['refs'])) > 1 else 'One source'} {m['rest']} {' '.join(m['refs'].split())}{m['end']}", reply)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]{2,}", " ", reply)).strip()


def is_meta(sentence: str) -> bool:
    """Whether a sentence says something about the answer and nothing about the subject: that nothing was found, what the writer
    could not do, or what the person might do next. No source backs such a sentence, and none has to."""
    return _META.match(sentence.strip()) is not None


def without_note(reply: str, gaps: list[str]) -> str:
    """The answer without the writer's own words on what was not found, when code already tells it beside the answer: a
    last paragraph that lists the parts, or a sentence that says that "the passages do not mention" one."""
    if not gaps:
        return reply
    body, _, last = reply.rstrip().rpartition("\n\n")
    lines = [re.sub(r"^\s*[-*]\s+", "", x).strip(" .").casefold() for x in last.splitlines() if x.strip()]
    known = {g.strip(" .").casefold() for g in gaps}
    if body and any(x in known for x in lines) and all(x in known or x.endswith(":") for x in lines):
        reply = body
    return re.sub(r"\n{3,}", "\n\n", _LACKING.sub("", reply)).strip() or reply


def without_promises(reply: str) -> str:
    """The answer without a sentence in which the writer says that it is watching for something or will tell the person later:
    nothing stands behind it (VOX-WCH-007). A sentence with a citation says what a source says, and stays."""
    parts = re.split(r"((?<=[.!?])[ \t]+|\n+)", reply)
    kept = [x for x in parts if re.search(r"\[\d", x) or find_standing_claim(x) is None]
    return "".join(kept).strip() if len(kept) < len(parts) else reply


def showable(text: str, *, a_subject: bool) -> str:
    """As much of a draft as may be shown: the marker is a word between the model and us, and never reaches a reader."""
    if a_subject:
        return "" if MARKER.startswith(text.strip(" \t\r\n`'\"*")) or found_nothing(text) else text
    if (at := text.find(MARKER)) >= 0:
        return text[:at].rstrip("`'\"*")
    tail = next((n for n in range(len(MARKER) - 1, 0, -1) if text.endswith(MARKER[:n])), 0)
    return text[: len(text) - tail] if tail else text


def whole_sentences(text: str) -> str:
    """What was written before the time ran out, up to its last whole sentence."""
    ends = [m.end() for m in _END.finditer(text)]
    return text[: ends[-1]].rstrip() if ends else ""


def split_claims(answer: str, unchecked: list[str] | None = None) -> list[dict]:
    """Sentences with the passage numbers they cite. A citation after the full stop belongs to the sentence before it.

    Layout is not a claim: headings, the head of a table and a line that only introduces a list are left out, and a table row counts as one.
    A formula belongs to the sentence before it, so it is checked with the passages which that sentence cites.
    Code is left out here, because `verify` compares it with the passages itself.
    `unchecked` is given the short sentences that are left out."""
    def plain(tex: str) -> str:
        return " ".join(tex.translate(str.maketrans("[]|", "() ")).split())  # `a[0]` is not a citation, and a bar in a formula is not a table

    answer = FENCE.sub("\n", answer)
    answer = re.sub(r":(\s*(?:\[[\d,\s]+\]\s*)*)(?=\$\$|\\\[)", r"\1", answer)  # "The loss is:" before a formula does not introduce a list
    answer = MATH.sub(lambda m: f" {plain(m[1] or m[2])}.", answer)
    text = re.sub(r"`([^`\n]+)`|(?<!\$)\$(?=\S)([^$\n]+?)(?<=\S)\$(?!\d)", lambda m: plain(m[1] or m[2]), answer)
    lines, out = text.split("\n"), []
    for i, line in enumerate(lines):
        table = "|" in line
        if re.match(r"\s*#{1,6}\s", line) or (table and (RULE.fullmatch(line) or (i + 1 < len(lines) and "|" in lines[i + 1] and RULE.fullmatch(lines[i + 1])))):
            continue
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", line).replace("**", "").strip()
        if table:
            parts = [", ".join(c.strip() for c in line.strip("|").split("|") if c.strip())]
        else:
            parts = re.split(r"(?<=[.!?])\s+", re.sub(r"([.!?])\s*((?:\[\d+(?:,\s*\d+)*\]\s*)+)", r" \2\1 ", line).strip())
        for s in parts:
            refs = [int(n) for g in re.findall(r"\[([\d,\s]+)\]", s) for n in g.split(",") if n.strip()]
            said = re.sub(r"\s*\[[\d,\s]+\]", "", s).strip()
            if not re.search(r"\w", said) or (said.endswith(":") and not refs):
                continue
            if len(said.split()) >= 4 or refs or re.search(r"\d", said):
                out.append({"text": said, "refs": refs})
            elif unchecked is not None:
                unchecked.append(said)
    return out


# ── two passages that say the same ───────────────────────────────────────────


def _said(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"[^\W_]+", text.casefold())
    return {tuple(words[i:i + 3]) for i in range(max(1, len(words) - 2))}


def near_copy(one: str, other: str) -> bool:
    """The same passage twice, or in two editions of a book: most of the shorter one stands in the other."""
    a, b = _said(one), _said(other)
    return len(a & b) >= 0.8 * min(len(a), len(b)) and min(len(a), len(b)) >= 0.5 * max(len(a), len(b))


def better_copy(new: dict, old: dict, question: str) -> bool:
    """Which of two copies stays: the book the question names, then the newer one as far as its title says a year."""
    def rank(e: dict) -> tuple[bool, int]:
        years = [int(y) for y in re.findall(r"\b(?:19|20)\d\d\b", e["title"])]
        editions = [int(n) for n in re.findall(r"\b(\d{1,2})(?:st|nd|rd|th) ed", e["title"], re.I)]
        return e["title"].casefold() in question.casefold(), max([*years, *editions], default=0)
    return rank(new) > rank(old)


# ── a list that code made and counted ────────────────────────────────────────

_NUMBERS = {w: n for n, w in enumerate("no one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
                                       "seventeen eighteen nineteen twenty".split())}
_COUNTED = re.compile(r"\b(\d{1,3}|" + "|".join(_NUMBERS) + r")\s+(?:[a-z-]+\s+){0,2}?"
                      r"(?:events?|meetings?|appointments?|entries|reminders?|to-dos?|todos?|tasks?|items?|promises?|commitments?)\b", re.I)


def wrong_count(claim: str, counts: list[int]) -> bool:
    """Whether a sentence counts the entries of a list otherwise than the list does. `counts` are the numbers that are
    true of it: all of them, and those of each day."""
    said = [int(w) if w.isdigit() else _NUMBERS[w.lower()] for w in _COUNTED.findall(claim)]
    return any(n not in counts for n in said if n != 1)     # "one event is a party" counts nothing
