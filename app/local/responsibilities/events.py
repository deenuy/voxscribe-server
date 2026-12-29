"""The kinds of event a watch can look out for: how a text names one, what is searched for, and how it is said. Pure.

An event that is none of these is taken in the person's own words (OTHER): a text names it when it has most of them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

OTHER = "other"


@dataclass(frozen=True)
class Event:
    named: re.Pattern[str]          # in a text, or in what the person says
    search: tuple[str, ...]         # words for a search of news
    noun: str                       # "I would look for news of {noun}"
    ask: str = "Which company?"


def _words(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE)


EVENTS: dict[str, Event] = {
    "leaves": Event(_words(r"resig\w*|step(?:s|ped|ping)? (?:down|aside|back)|st(?:and(?:s|ing)?|ood) down|oust\w*|depart\w*|leav(?:e|es|ing)|left|quits?|quitting"
                           r"|(?:is|be|been|being|was|gets?|got) (?:fired|sacked|removed|replaced|dismissed|let go)|fires|fired|sacks|dismiss\w*|exits?|exiting|retir(?:e|es|ed|ing|ement)"
                           r"|successor|succeeds?|succeeded|replacement|new (?:ceo|chief executive|chief|cfo|chair\w*)|(?:ceo|chief executive|leadership) transition"),
                    ("resigns", "resigned", "resignation", "\"steps down\"", "\"stepping down\"", "ousted", "departure", "successor"), "{who} leaving"),
    "bought": Event(_words(r"acqui(?:re|res|red|ring|sition)\w*|take-?overs?|taken over|buy-?outs?|merg(?:e|es|ed|er|ers|ing)|bought|buys|buying|sold|(?:for|up for) sale|takes? over"),
                    ("acquire", "acquires", "acquisition", "takeover", "buyout", "merger"), "a takeover or a merger with {who}"),
    "publishes": Event(_words(r"releas(?:e|es|ed|ing)|launch(?:es|ed|ing)?|unveil(?:s|ed|ing)?|publish(?:es|ed|ing)?|announc(?:e|es|ed|ing) (?:a |the |its |their )?new|comes? out with"),
                       ("releases", "launches", "unveils", "publishes", "launch"), "something new from {who}", "From which company?"),
    "bankrupt": Event(_words(r"(?:(?:fil(?:e|es|ed|ing)|goes|go|going|went) (?:for )?)?bankrupt\w*|insolven\w*|chapter 11|goes? (?:bust|under)|(?:into|in) administration|liquidat\w*|collaps(?:e|es|ed|ing)"),
                      ("bankruptcy", "bankrupt", "insolvency", "\"chapter 11\""), "a bankruptcy of {who}"),
    "job_cuts": Event(_words(r"lay-?offs?|lays? off|laying off|laid off|job cuts?|cut(?:s|ting)? (?:\w+ ){0,2}jobs|redundanc\w*"),
                      ("layoffs", "\"job cuts\"", "\"lays off\"", "redundancies"), "job cuts at {who}"),
    "strike": Event(_words(r"strikes?|striking|walk-?outs?|industrial action"), ("strike", "walkout"), "a strike at {who}"),
    "recall": Event(_words(r"recalls?|recalled|recalling"), ("recall", "recalls"), "a recall by {who}"),
    "sued": Event(_words(r"sued|sues|suing|lawsuits?|indict\w*|charged with|investigat\w*"), ("sued", "lawsuit", "investigation", "indicted"), "a lawsuit or an investigation about {who}", "Which company or person?"),
    "listed": Event(_words(r"ipo|go(?:es|ing)? public|public offering|(?:stock )?listing"), ("IPO", "\"public offering\"", "\"goes public\""), "{who} going public"),
}

ROLES: dict[str, re.Pattern[str]] = {
    "CEO": _words(r"c\.?e\.?o\.?'?s?|chief executive(?: officer)?s?"),
    "CFO": _words(r"cfo|chief financial officer|finance chief"),
    "CTO": _words(r"cto|chief technology officer"),
    "COO": _words(r"coo|chief operating officer"),
    "chair": _words(r"chair(?:man|woman|person)?"),
    "president": _words(r"president"),
    "founder": _words(r"(?:co-?)?founder"),
    "head coach": _words(r"(?:head )?coach|manager"),
}
_THE = {"CEO", "CFO", "CTO", "COO", "chair", "president", "founder", "head coach"}
_SMALL = frozenset("the a an of at in on from for and or to with by is are was be its his her their that this when if new any some about news".split())
_LEGAL = re.compile(r"[,\s]+(?:inc|corp|corporation|co|company|ltd|limited|llc|plc|gmbh|ag|sa|nv|group|holdings?)\.?$", re.IGNORECASE)


def event_in(text: str) -> str | None:
    """The kind of event a text names; the one that is named first."""
    found = [(m.start(), kind) for kind, e in EVENTS.items() if (m := e.named.search(text))]
    return min(found)[1] if found else None


def role_in(text: str) -> str | None:
    found = [(m.start(), role) for role, pattern in ROLES.items() if (m := pattern.search(text))]
    return min(found)[1] if found else None


def plain(text: str) -> str:
    """For comparing: lower case, no marks, one space."""
    return " ".join(re.sub(r"[^\w\s]", " ", re.sub(r"['’]s\b|['’]", "", text.casefold())).split())


def bare(subject: str) -> str:
    """A company's name without "Inc.": papers leave that out."""
    return _LEGAL.sub("", subject).strip(" ,") or subject


def content(words: str) -> list[str]:
    return [w for w in plain(words).split() if w not in _SMALL and len(w) > 2]


def about_subject(subject: str, text: str) -> bool:
    return re.search(rf"\b{re.escape(plain(bare(subject)))}\b", plain(text)) is not None


def names_event(event: str, event_words: str | None, text: str) -> bool:
    if event in EVENTS:
        return EVENTS[event].named.search(text) is not None
    wanted, there = {w[:5] for w in content(event_words or "")}, {w[:5] for w in content(text)}
    return bool(wanted) and len(wanted & there) * 2 > len(wanted)


def who(subject: str, role: str | None) -> str:
    return f"the {role} of {subject}" if role else subject


def topic(subject: str, role: str | None, event: str, event_words: str | None) -> str:
    """What is watched, to be said: "the CEO of Example Robotics leaving"."""
    if event in EVENTS:
        return EVENTS[event].noun.format(who=who(subject, role))
    return f"{who(subject, role)}: {event_words}"


def search_words(event: str, event_words: str | None) -> tuple[str, ...]:
    return EVENTS[event].search if event in EVENTS else tuple(content(event_words or "")[:5])
