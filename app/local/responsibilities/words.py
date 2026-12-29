"""From what a person says to a watch (VOX-WCH-001, VOX-RSP-002). Pure rules: no model reads or decides anything here.

    request(text, now=, tz=)     "watch the news for ..." -> Request, or None when it asks for no standing work
    completed(request, answer)   the same with what was missing, from the answer to "Which company?"
    order(text)                  stop, pause, resume, again ("keep going"), change (how often), enough
    every(text)                  a rhythm in seconds

A plain "tell me when ..." is a watch only when it names an event that is in the news and whom it is about. "Tell me when my timer
ends" and "tell me when the bridge was built" are not.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo

from app.local.responsibilities import events as ev
from app.local.voice import spoken_time as st

_I = re.IGNORECASE
_LEAD = re.compile(r"^(?:(?:hey|hi|ok|okay|so|and|well|please|now|oh|yes|also|then)\b[,!. ]*)*(?:(?:vox|box|fox)\b[,!. ]*)?"
                   r"(?:(?:please|can you|could you|would you|will you|i want you to|i'?d like you to|i need you to|you should|go and|just|also"
                   r"|(?:spin up|start|create|get|have|use) an agent(?: that| who| which)?(?: to| and)?)\b[, ]*)*", _I)
_ANY = r"(?:(?:any|the|a|some|more|breaking|latest) )*"
_NEWS = r"(?:newss?|headlines?|papers?|press|reports?|signs?|hints?|articles?|stor(?:y|ies))"
_LINK = r"(?:[, ]+(?:on|for|about|of|that|if|when|whether|in case|regarding|to see (?:if|whether|when)|and (?:see|tell me|let me know) (?:if|when|whether)))*"
_STRONG = re.compile(
    rf"^(?:keep )?(?:watch(?:ing)?|monitor(?:ing)?|follow(?:ing)?|scan(?:ning)?|check(?:ing)?)(?: out)?(?: for| in)? {_ANY}{_NEWS}\b{_LINK}"
    rf"|^(?:watch(?: out)?|look(?: ?out)|be on the (?:look ?out|watch)|keep (?:looking|watching)|keep watch|stay alert) for\b(?: {_ANY}{_NEWS}\b{_LINK})?"
    rf"|^keep (?:an? |your )?(?:close |sharp |careful )?(?:eyes?|ears?|watch|tabs|track)(?: open| peeled| out)?(?: on| for| of)\b(?: {_ANY}{_NEWS}\b{_LINK})?"
    rf"|^monitor\b(?: {_ANY}{_NEWS}\b{_LINK})?"
    rf"|^(?:(?:immediately )?(?:tell|notify|alert|inform|ping|message)(?: me)?|let me know)(?: immediately| at once| right away)?"
    rf"(?: (?:(?:when|if|once|as soon as|the moment) (?:there(?:'?s| is| are)|you (?:see|find|hear|get|read)) {_ANY}{_NEWS}|as soon as|the (?:moment|minute|second|instant)|at the first {_NEWS}))\b{_LINK}", _I)
_WEAK = re.compile(r"^(?:(?:tell|notify|alert|inform|ping|message) me|let me know) (?:when|if|once|whenever|in case)\b|^(?:keep )?watch(?:ing)?\b(?! out\b)", _I)
_OURS = re.compile(r"^\W*(?:my|our|your|me|i|we|you|it|it's|that|this|these|those|them|he|she|they|dinner|lunch|the (?:time|weather|oven|kids?|dog|cat|timer|door|pot|baby|meeting|call|house|laundry|washing)|what|how|where|who|why)\b", _I)
_NAMELESS = re.compile(r"^\W*(?:it|that|this|them)\W*$", _I)

# Where what is to be watched ends and the rest of the request begins.
_AFTER = re.compile(
    r"[,.;!]?\s+(?:(?:and|then|but|so|please)[, ]+)*(?:(?:immediately|at once|right away)[, ]+)?(?:"
    r"(?:keep|hold|stay|go)(?: on)? (?:watching|looking|going|on|at)\b.*|(?:come|get) back\b.*"
    r"|(?:tell|notify|alert|inform|ping|message|wake|update|warn) me\b.*|(?:let|and let) me know\b.*"
    r"|until\b.*|till\b.*|(?:however|no matter how|for as) long\b.*|for (?:the )?(?:next )?(?:an?|one|two|three|four|five|six|seven|ten|\d+|few|couple of)[ -](?:hours?|days?|weeks?|months?)\b.*"
    r"|every (?:\w+[ -])?(?:minutes?|hours?|day|morning|evening|few)\b.*|once (?:an?|every)\b.*|hourly\b.*|daily\b.*"
    r"|so (?:that )?i\b.*|because\b.*|as soon as\b.*|this (?:might|may|could)\b.*|i (?:own|have|hold|want|need)\b.*|at the first\b.*|and as soon\b.*)", _I | re.DOTALL)
_SHARES = re.compile(r"\b(?:shares?|stocks?|trad(?:e|es|ing)|invest\w*|portfolio|position in|options?|sell|buy (?:more|some))\b", _I)
_ENDS = re.compile(r"\b(?:until|till|by) (?P<when>.+)$|\bfor (?:the )?(?:next )?(?P<long>(?:an?|one|two|three|four|five|six|seven|ten|\d+)[ -](?:hours?|days?|weeks?|months?))\b", _I)
_EVERY = re.compile(r"\bevery (?:(?P<n>\w+)[ -])?(?P<unit>minute|hour|day)s?\b|\b(?P<hourly>hourly|once an hour|every hour)\b|\b(?P<daily>daily|once a day|every (?:day|morning|evening))\b", _I)
_EDGES = re.compile(r"^(?:(?:the|a|an|of|at|in|on|from|for|by|with|who|which|that|whose|when|if|whether|is|are|was|were|be|being|been|gets?|has|have|had|will|may|might|its?|his|her|their|some|any|somebody|someone|anyone|one|to|and|or|as|about|over|news|company|firm|person|happens?|announces?|decides?|soon|finally)\b[\s,']*)+"
                    r"|(?:[\s,']*\b(?:the|a|an|of|at|in|on|from|for|by|with|who|which|that|when|if|is|are|was|be|being|been|gets?|has|have|will|may|might|its?|his|her|their|to|and|or|as|about|over|company|announces?|decides?|soon|finally))+$|['’]s?$", _I)
_PAST = re.compile(r"\b(?:was|were|did|\w+ed|bought|sold|left)\b", _I)
_TO_COME = re.compile(r"\b(?:is|are|gets?|has|be|been)\b", _I)
LEAST_S, MOST_S = 300, 7 * 86400


@dataclass(frozen=True)
class Request:
    words: str
    subject: str | None
    role: str | None
    event: str | None                   # None: it was not said
    event_words: str | None = None
    every_s: int | None = None          # None: the usual
    until: datetime | None = None
    shares: bool = False

    @property
    def missing(self) -> str | None:
        """The one question that has to be asked."""
        if self.subject is None:
            return ev.EVENTS[self.event].ask if self.event in ev.EVENTS else "Which company or person, and what should happen?"
        return f"What should happen with {self.subject}?" if self.event is None else None


def cleaned(text: str) -> str:
    text = re.sub(r"\s+", " ", text.replace("’", "'").replace("“", '"').replace("”", '"')).strip()
    return _LEAD.sub("", text).strip()


def _trim(text: str) -> str:
    before = None
    while before != text:
        before, text = text, _EDGES.sub("", text.strip(" \t.,;:!?\"'")).strip(" \t.,;:!?\"'")
    return text


def _named(text: str) -> str:
    """As a name is written, when it was heard or typed without capitals."""
    return text if any(c.isupper() for c in text) else " ".join(w if w in ev._SMALL else w.capitalize() for w in text.split())


def _parts(body: str) -> tuple[str | None, str | None, str | None]:
    """(subject, role, event) of "the CEO of Example Robotics resigning"."""
    event, role, rest = ev.event_in(body), ev.role_in(body), body
    for pattern in (ev.EVENTS[event].named if event else None, ev.ROLES[role] if role else None):
        if pattern is not None:
            rest = pattern.sub("|", rest)
    pieces = [(m.group(0), p) for m in re.finditer(r"[^|]+", rest) if (p := _trim(m.group(0)))]
    if role:                            # "Tim Stone resigning as CEO of Example Robotics": the company is what the news names
        pieces = [x for x in pieces if re.match(r"\s*(?:of|at|from|for)\b", x[0])] or pieces
    subject = max((p for _, p in pieces), key=lambda p: len(p.split()), default=None)
    if subject is not None and (len(subject.split()) > 8 or _NAMELESS.match(subject)):
        subject = None
    return _named(subject) if subject else None, role, event


def request(text: str, *, now: datetime, tz: tzinfo) -> Request | None:
    said = cleaned(text)
    strong = _STRONG.match(said)
    found = strong or _WEAK.match(said)
    if found is None:
        return None
    body = " " + said[found.end():].strip()
    tail = _AFTER.search(body)
    body, rest = (body[:tail.start()], body[tail.start():]) if tail else (body, "")
    if _OURS.match(body) and not _NAMELESS.match(body):
        return None
    subject, role, event = _parts(body)
    if strong is None and (event is None or subject is None or _PAST.search(body) and not _TO_COME.search(body)):
        return None                     # "tell me when Marsh Mill was bought" is a question about the past
    if subject is None and event is None and role is None and not re.search(_NEWS, said, _I):
        return None                     # "watch out for that" is a warning and no request
    return Request(said, subject, role, event, every_s=every(rest), until=_until(rest, now, tz), shares=_SHARES.search(rest) is not None)


def completed(asked: Request, answer: str) -> Request | None:
    """What was missing, from the answer to the question; None when the answer has it not either."""
    said = re.sub(r"^(?:it'?s|that'?s|the (?:company|person|name) is|(?:they|it) (?:is|are) called|called)\s+|[, ]+(?:please|thanks|thank you)$", "", cleaned(answer).strip(" .!"), flags=_I)
    said = _trim(re.sub(r"[, ]+(?:please|thanks|thank you)$", "", said, flags=_I))
    if not said or len(said.split()) > 14 or answer.rstrip().endswith("?"):
        return None
    subject, role, event = _parts(said)
    if asked.subject is None:
        done = replace(asked, subject=subject, role=asked.role or role, event=asked.event or event)
        return done if done.subject and done.event else None
    if event is not None:
        return replace(asked, event=event, role=asked.role or role)
    words = " ".join(w for w in said.split() if w.lower() not in ("it", "they"))
    return replace(asked, event=ev.OTHER, event_words=words) if ev.content(words) and not re.match(r"(?:any|every)thing\b|any news\b", words, _I) else None


def every(text: str) -> int | None:
    found = _EVERY.search(text)
    if found is None:
        return None
    if found["hourly"] or found["daily"]:
        return 3600 if found["hourly"] else 86400
    n = found["n"]
    count = 1 if not n else int(n) if n.isdigit() else next((i for i in range(1, 61) if st.number_words(i) == n.lower()), {"few": 5, "other": 2, "half": 0}.get(n.lower()))
    if count is None:
        return None
    seconds = 1800 if n and n.lower() == "half" else count * {"minute": 60, "hour": 3600, "day": 86400}[found["unit"].lower()]
    return min(max(seconds, LEAST_S), MOST_S)


def _until(text: str, now: datetime, tz: tzinfo) -> datetime | None:
    """A day or a length that ends it. "Until it happens" and "until I tell you to stop" are no dates."""
    found = _ENDS.search(text)
    if found is None:
        return None
    if found["long"]:
        n, unit = re.split(r"[ -]", found["long"].lower())
        count = int(n) if n.isdigit() else 1 if n in ("a", "an") else next(i for i in range(1, 11) if st.number_words(i) == n)
        return now + timedelta(hours=count * {"hour": 1, "day": 24, "week": 168, "month": 720}[unit.rstrip("s")])
    days = st.parse_day_range(f"on {found['when']}", now=now, tz=tz)
    if days is None:
        return None
    end = days.end if isinstance(days.end, datetime) else None
    return end.astimezone(UTC) if end is not None and end > now else None


# ── what is said about a watch that is there ─────────────────────────────────

STOP, PAUSE, RESUME, AGAIN, CHANGE, ENOUGH = "stop", "pause", "resume", "again", "change", "enough"
_ORDERS = tuple((kind, re.compile(pattern, _I)) for kind, pattern in (
    (STOP, r"^(?:you can |you may )?(?:stop|quit|cancel|end|drop|forget(?: about)?)(?: with)? (?:watching|looking (?:out )?for|monitoring|keeping an eye(?: out)?(?: on| for)?|(?:the|my|that|this|your) watch(?:es)?|all (?:the |my )?watches)\b(?P<what>.*)$"),
    (STOP, r"^(?:you don't (?:have|need) to|don't) (?:watch|look (?:out )?for|monitor)\b(?P<what>.*?)(?: any ?more)?$"),
    (PAUSE, r"^(?:pause|suspend)(?: watching| (?:the|my|that|this) watch(?:es)?)\b(?P<what>.*)$"),
    (RESUME, r"^(?:resume|continue|restart|start again)(?: with)?(?: watching| (?:the|my|that|this) watch(?:es)?)\b(?P<what>.*)$"),
    (CHANGE, r"^(?:check|look|watch)(?P<what>.*?) (?=every\b|hourly|once an? )"),
    (ENOUGH, r"^(?:ok(?:ay)?[, ]+)?(?:that'?s|that is) enough(?:[, ]+thanks?(?: you)?)?(?P<what>)$"),
    (AGAIN, r"^(?:keep (?:going|watching|looking|at it)|go on|carry on|start (?:it )?again|keep on(?: watching)?)(?P<what>.*)$"),
))


def order(text: str) -> tuple[str, str] | None:
    """(the order, the words that say which watch)."""
    said = cleaned(text).strip(" .!?,")
    for kind, pattern in _ORDERS:
        if (found := pattern.match(said)) is not None:
            return kind, _trim(re.sub(r"\b(?:please|for me|now|any ?more|for now|again)\b", "", found["what"]))
    return None
