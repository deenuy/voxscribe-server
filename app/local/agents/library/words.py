"""What a person asks of their own books, read from the words by rule. Pure: no model, no I/O and no log.

    read(request, recent=None)      an Ask, or None: these words are not for the library
    read(request, here=True)        the same for words said on the library's own page: they are about books, so a title needs no
                                    capitals and no word "book". What is no question for a library is still None

It is a small grammar and not a list of sentences. What surrounds a question is taken off ("Hey Vox, could you
please tell me ..."), then "in my library". What is left is a form with a book in it, and a subject, an author or
page numbers. How sure the words have to be that they name a book depends on the form:

    ANY         the form itself is about a book: chapters, the author of, page 28 of
    TITLE       it has to look like a title, three words or more ("AI-Powered Search"), or be called a book
    CALLED      it has to be called a book, or stand in quotation marks: "who wrote Hamlet" is no question for
                the library, "who wrote the book Hamlet" is

"It", "that book" and "the next ones" mean something only just after an answer from the library (recent.py).
What is about a day, a calendar or a reminder is never read as a title that nobody called a book.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, replace
from typing import Any

from app.local.agents.library.titles import plain, telling
from app.local.tools import calc

FIND, TITLE, BY = "find", "title", "by"                             # books on a subject, one title, one author
AUTHOR, YEAR, LENGTH = "author", "year", "length"                   # one fact about one book
CHAPTERS, ABOUT, PAGES, WITHIN = "chapters", "about", "pages", "within"
PASSAGES, NO_MORE = "passages", "no_more"

ANY, LOOKS, CALLED = 0, 1, 2
LAST_PAGE = -1
MAX_CHARS = 200                 # of a title or a subject
MAX_ASKED = 500                 # every turn is read, and a question for the library is short


@dataclass(frozen=True)
class Ask:
    kind: str
    book: str = ""                  # the title as the person said it
    subject: str = ""               # the subject, or the author for BY
    first: int = 0                  # pages; LAST_PAGE for "the last page"
    last: int = 0
    yes_no: bool = False            # "do I have ...": the answer begins with yes, or says that there is none
    document: dict[str, Any] | None = None      # the book, when an answer just before told which one it is
    offset: int = 0                 # for the next ones

    def record(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def of(cls, record: Mapping[str, Any]) -> Ask:
        return cls(**{f.name: record[f.name] for f in fields(cls)})


# ── the parts ────────────────────────────────────────────────────────────────

_OPENING = re.compile(
    r"^(?:(?:(?:hey|hi|hello|ok|okay)\s+)?vox|hey|please|and|so|then|well|ok|okay|sorry|(?:can|could|would|will)\s+you(?:\s+please)?"
    r"|i(?:\s+would|'d)?\s+(?:want|need|like|wish)\s+(?:you\s+)?to(?:\s+know)?|do\s+you\s+know|let\s+me\s+know|tell\s+(?:me|us)"
    r"|i\s+wonder)\b[\s,:]*", re.IGNORECASE)
_CLOSING = re.compile(
    r"(?:[\s,]*\b(?:please|thanks|thank\s+you|for\s+me|briefly|in\s+short|in\s+a\s+few\s+words)"
    r"|[\s,.?!]+(?:and\s+|please\s+|always\s+)*(?:cite|name|quote|give|with|tell\s+me)\s+(?:me\s+)?(?:the\s+|your\s+|its\s+|a\s+)?(?:exact\s+)?"
    r"(?:book|title|page|source)s?(?:\s+(?:and|or)\s+(?:the\s+)?(?:page|title|source)s?)?(?:\s+numbers?)?)[\s.,?!]*$", re.IGNORECASE)
_WHERE = r"(?:library|books|book\s*shelf|shelf|shelves)"
_MINE = re.compile(rf"\s*\b(?:in|from|on|through|of|inside)\s+(?:my|our|the)\s+(?:own\s+)?(?:e-?book\s*|book\s*)?{_WHERE}\b", re.IGNORECASE)

_B, _S = r"(?P<book>.+?)", r"(?P<subject>.+)"
_WORK = r"(?:e-?books?|books?|papers?|articles?|reports?)"
_ON = r"(?:about|on|regarding|covering|concerning)"
_OF = r"(?:of|in|for|from|inside)"
_HAVE = r"(?:(?:do|did)\s+(?:i|we)\s+(?:have|own)|have\s+(?:i|we)(?:\s+got)?)"
_FETCH = (r"(?:(?:show|list|give|read|name|find|get|see|open|display|tell)(?:\s+(?:for\s+)?(?:me|us))?(?:\s+(?:out|aloud))?\s+"
          r"|what(?:'s|\s+is|\s+are|\s+was)\s+(?:in\s+|on\s+|at\s+|written\s+(?:in|on)\s+)?)?")
_CHAPTERS = r"(?:(?:the|all|its)\s+)*(?:chapters?(?:\s+(?:list|titles?|names?))?|table\s+of\s+contents?|list\s+of\s+(?:the\s+)?chapters)"
_NUMBER = (r"(?:\d{1,5}|(?:(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
           r"|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred(?:\s+and)?|thousand(?:\s+and)?)(?:[\s-]+|\b))+)")
_PAGE = (rf"(?:the\s+)?(?:pages?\s+(?:numbers?\s+|no\.?\s+)?(?P<first>{_NUMBER})(?:\s*(?:,|to|-|–|and|until|till|through|up\s+to)\s*(?:page\s+)?"
         rf"(?P<last>{_NUMBER}))*|(?P<end>first|last)\s+page)")
_BY = r"(?:(?:written|authored)\s+by|by|(?:from|of|by)\s+(?:the\s+)?(?:author|writer))"
_SAY = r"(?:say|says|write|writes|tell|tells|mention|mentions|teach|teaches|explain|explains|recommend|recommends|suggest|advise|think)(?:\s+(?:me|us))?"

# (kind, the form, how sure it has to be that the words name a book). The first that fits is taken.
_FORMS: tuple[tuple[str, re.Pattern[str], int], ...] = tuple((kind, re.compile(shape, re.IGNORECASE), sure) for kind, shape, sure in (
    (CHAPTERS, rf"(?:what|which|how\s+many)\s+(?:are\s+)?{_CHAPTERS}\s+(?:(?:are\s+there|there\s+are|is|are)\s+)?{_OF}\s+{_B}", ANY),
    (CHAPTERS, rf"(?:what|which|how\s+many)\s+(?:are\s+|is\s+)?{_CHAPTERS}\s+(?:does|do|did)\s+{_B}(?:\s+(?:have|has|contain|got))?", ANY),
    (CHAPTERS, rf"(?:what|which|how\s+many)\s+{_CHAPTERS}\s+(?:has|have|contains)\s+{_B}(?:\s+got)?", ANY),
    (CHAPTERS, rf"(?:what|which|how\s+many)\s+{_CHAPTERS}\s+{_B}\s+(?:has|have|contains)", ANY),
    (CHAPTERS, rf"{_FETCH}{_CHAPTERS}\s+{_OF}\s+{_B}", ANY),
    (CHAPTERS, rf"{_FETCH}{_B}(?:'s)?\s+(?:chapters|table\s+of\s+contents)", LOOKS),

    (PAGES, rf"what\s+(?:does|do)\s+{_B}\s+say\s+(?:on|at|in)\s+{_PAGE}", ANY),
    (PAGES, rf"(?:{_FETCH}|what\s+does\s+it\s+say\s+on\s+|go\s+to\s+){_PAGE}\s+(?:out\s+)?{_OF}\s+{_B}", ANY),
    (PAGES, rf"(?:(?:in|from)\s+{_B}[\s,]+{_FETCH}|(?:read|open|show)(?:\s+(?:me|us))?\s+{_B.replace('book', 'read')}[\s,]+(?:(?:at|on|from)\s+)?){_PAGE}", ANY),

    (LENGTH, rf"how\s+many\s+pages\s+(?:does|do|has|have|is|are\s+(?:there\s+)?in)\s+{_B}(?:\s+(?:have|has|got|long))?", LOOKS),
    (LENGTH, rf"how\s+long\s+is\s+{_B}", CALLED),
    (YEAR, rf"when\s+(?:was|were)\s+{_B}\s+(?:published|printed)", LOOKS),
    (YEAR, rf"when\s+(?:was|were|did)\s+{_B}\s+(?:written|released|come\s+out|appear)", CALLED),
    (YEAR, rf"(?:from\s+)?(?:what|which)\s+year\s+(?:is|was)\s+{_B}(?:\s+(?:from|published|written|released|printed))?", CALLED),
    (YEAR, rf"how\s+old\s+is\s+{_B}", CALLED),

    (AUTHOR, rf"(?:who(?:'s|\s+is|\s+are|\s+was|\s+were)\s+)?(?:the\s+)?(?:authors?|writers?)\s+(?:of|for)\s+{_B}", ANY),
    (AUTHOR, rf"(?:who|(?:which|what)\s+(?:author|writer))\s+(?:wrote|has\s+written|authored)\s+{_B}", CALLED),
    (AUTHOR, rf"by\s+whom?\s+(?:is|was)\s+{_B}(?:\s+written)?", CALLED),
    (AUTHOR, rf"{_B}\s+(?:is|was)\s+(?:written\s+)?by\s+whom?", CALLED),

    (ABOUT, rf"what(?:'s|\s+is|\s+was)\s+{_B}\s+(?:all\s+)?about", LOOKS),
    (ABOUT, rf"(?:about\s+what\s+is|what\s+(?:is\s+about|about\s+is))\s+{_B}", LOOKS),
    (ABOUT, rf"what\s+(?:does|do)\s+{_B}\s+(?:cover|teach|discuss|talk\s+about|deal\s+with)", LOOKS),
    (ABOUT, rf"(?:summari[sz]e|sum\s+up)\s+{_B}", LOOKS),
    (ABOUT, rf"(?:(?:make|give|write|show|read)\s+)?(?:(?:me|us)\s+)?(?:(?:a|the)\s+)?(?:(?:short|brief|quick)\s+)?(?:summary|overview|synopsis|gist)\s+(?:of|for|about)\s+{_B}", LOOKS),
    (ABOUT, rf"(?:(?:something|more)\s+)?about\s+{_B}|(?:describe|explain)\s+{_B.replace('book', 'read')}", CALLED),
    (ABOUT, rf"what\s+{_B}\s+is\s+(?:all\s+)?about", LOOKS),

    (WITHIN, rf"what\s+(?:does|do)\s+{_B}\s+{_SAY}\s+(?:about|on|regarding|of)\s+{_S}", LOOKS),
    (WITHIN, rf"what\s+{_B}\s+{_SAY}\s+(?:about|on|regarding)\s+{_S}", LOOKS),
    (WITHIN, rf"(?:which|what)\s+(?:pages?|chapters?|parts?)\s+(?:of|in)\s+{_B}\s+(?:is|are|talks?|deals?|says?\s+something)\s+(?:about|with)\s+{_S}", ANY),
    (WITHIN, rf"what\s+says?\s+{_B}\s+(?:about|on|regarding)\s+{_S}", LOOKS),
    (WITHIN, rf"(?:does|do|where\s+does|how\s+does)\s+{_B}\s+(?:mention|cover|discuss|explain|describe|define|treat|talk\s+about|deal\s+with|say\s+(?:anything|something)\s+(?:about|on))\s+{_S}", LOOKS),
    (WITHIN, rf"(?:what(?:'s|\s+is)\s+(?:said|written|there)\s+(?:about|on)|(?:find|search(?:\s+for)?|look\s+(?:up|for)))\s+{_S[:-1]}?)\s+in\s+{_B}", CALLED),
    (WITHIN, rf"(?:search|check|look\s+(?:in|into|through))\s+{_B}\s+for\s+{_S}", CALLED),
    (WITHIN, rf"(?:according\s+to|in)\s+{_B}\s*,\s*{_S}", CALLED),

    (TITLE, rf"(?:(?:find|open|show|get)(?:\s+(?:me|us))?|look\s+up|look\s+for|search\s+for|is\s+there|{_HAVE})\s+(?:a\s+copy\s+of\s+)?{_B}", CALLED),
))

_TITLE_FORM = _FORMS[-1][1]

_MANY = r"(?:what|which|how\s+many)"
_SOME = r"(?:(?:any|some|all|a|an|other|more|the|my)\s+)*"
_AUTHOR = r"(?P<subject>.+?)"
_BY_AUTHOR = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"{_MANY}\s+(?:other\s+)?(?:{_WORK}|titles?)\s+(?:{_HAVE}\s+|are\s+(?:there\s+)?)?{_BY}\s+{_AUTHOR}(?:\s+{_HAVE})?",
    rf"{_MANY}\s+(?:{_WORK}|titles?)\s+of\s+{_AUTHOR}\s+{_HAVE}",
    rf"(?P<yes>{_HAVE}|is\s+there|are\s+there)\s+{_SOME}(?:{_WORK}|titles?|anything|something)\s+{_BY}\s+{_AUTHOR}",
    rf"(?:(?:find|show|list|give|get|search\s+for|look\s+(?:up|for))\s+)?(?:(?:me|us)\s+)?{_SOME}(?:{_WORK}|titles?)\s+{_BY}\s+{_AUTHOR}",
))
# These say themselves that the person's own books are meant, or "in my library" was said and taken off.
_BY_AUTHOR_MINE = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"(?:what\s+(?:{_HAVE}|is\s+there)|(?:find|show|list)(?:\s+me)?\s+(?:anything|everything|something|{_WORK}))\s+(?:by|from)\s+{_AUTHOR}",
    rf"(?P<yes>{_HAVE}|is\s+there|are\s+there)\s+{_SOME}(?:{_WORK}|anything|something)\s+from\s+{_AUTHOR}",
    rf"{_MANY}\s+{_WORK}\s+(?:did|has|have)\s+{_AUTHOR}\s+(?:write|written)", rf"what\s+(?:did|has)\s+{_AUTHOR}\s+(?:write|written)",
))
_ON_SUBJECT = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"(?P<yes>{_HAVE})\s+{_SOME}{_WORK}\s+{_ON}\s+{_S}",
    rf"{_MANY}\s+{_WORK}\s+{_HAVE}\s+{_ON}\s+{_S}",
    rf"{_MANY}\s+{_WORK}\s+{_ON}\s+{_S[:-1]}?)\s+{_HAVE}",
    rf"(?:(?:find|show|list|give|get)\s+)?(?:(?:me|us)\s+)?(?:all\s+)?(?:my|our)\s+{_WORK}\s+{_ON}\s+{_S}",
    rf"(?:search|look|check|go)\s+(?:in\s+|through\s+)?(?:my|our)\s+(?:book\s*)?{_WHERE}\s+(?:for|about)\s+(?:{_SOME}{_WORK}\s+(?:{_ON}|by|for)\s+|(?:a|an|any|some|the)\s+)?{_S}",
))
_ON_SUBJECT_MINE = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"which\s+(?:ones?\s+)?(?:(?:is|are)\s+(?:about|on)|talks?\s+about|deals?\s+with|covers?|mentions?)\s+{_S}",
    rf"(?P<yes>{_HAVE}|is\s+there|are\s+there)\s+{_SOME}(?:{_WORK}|anything|something)\s+(?:{_ON}|for)\s+{_S}",
    rf"{_MANY}\s+(?:{_WORK}|titles?)\s+(?:are\s+(?:there\s+)?|is\s+|deal\s+with\s+|cover\s+)?(?:{_ON}\s+)?{_S[:-1]}?)(?:\s+(?:are|is)(?:\s+there)?)?",
    rf".*?\b(?:{_WORK}|anything|something)\s+(?:{_ON}|called|titled|for|by)\s+{_S}",
    rf"(?:find|look\s+up|look\s+for|search\s+for|search)\s+(?:me\s+)?{_S}",
))
_THE_LIBRARY = re.compile(r"\b(?:the|this)\s+(?:book\s+)?(?:library|books)\b", re.IGNORECASE)
_DO_YOU = re.compile(r"\bdo\s+you\s+(?:have|recommend|suggest)\b", re.IGNORECASE)
# On the library's page too, these ask for a calendar, a reminder or the web.
_ANOTHER_TOOL = re.compile(r"\b(?:my|our)\s+(?:calendar|schedule|agenda|reminders?|meetings?|appointments?|to-?dos?|mails?|e-?mails?|inbox|day|week)\b"
                           r"|^(?:search|look|browse|google|check)\b.*\b(?:the\s+(?:web|internet)|online|google)\b", re.IGNORECASE)
MAX_ALONE = 8                   # words of a title or a subject said with nothing around it
_IS_A_SENTENCE = re.compile(r"(?:what|which|who|whom|whose|when|where|why|how|is|are|am|was|were|do|does|did|can|could|will|would|shall|should|may|might"
                            r"|have|has|had|i|you|he|she|it|we|they|there|add|set|remind|remember|forget|cancel|delete|create|make|put|send|call|turn|start|stop|play"
                            r"|open|close|book\s+(?:a|an|the|me)|buy|order|write|translate|tell|say|thanks?|yes|no|hello|hi)\b", re.IGNORECASE)
_IS_HERE = re.compile(rf"is\s+{_B}(?:\s+there)?", re.IGNORECASE)
_OUR = re.compile(r"\b(?:my|our)\b", re.IGNORECASE)              # "the library" may be the one in town
_PASSAGES = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"what\s+(?:do|does|did)\s+(?:my|our)\s+(?:own\s+)?(?:books?|library)\s+{_SAY}\s+(?:about|on|regarding)\s+{_S}",
    rf"what\s+(?:my|our)\s+(?:own\s+)?(?:books?|library)\s+{_SAY}\s+(?:about|on|regarding)\s+{_S}",
    rf"(?:do|does)\s+(?:my|our|any\s+of\s+my)\s+(?:books?|library)\s+(?:say\s+(?:anything|something)\s+(?:about|on)|mention|talk\s+about|cover)\s+{_S}",
    rf"what\s+says?\s+(?:my|our)\s+(?:books?|library)\s+(?:about|on|regarding)\s+{_S}",
    rf"according\s+to\s+(?:my|our)\s+(?:own\s+)?(?:books|library)[\s,]+{_S}",
    rf"(?:search|look|check)\s+(?:in\s+|through\s+)?(?:my|our)\s+(?:book\s*)?{_WHERE}\s+for\s+(?:passages?|quotes?|pages?)\s+(?:{_ON}|with)\s+{_S}",
))
_PASSAGES_MINE = tuple(re.compile(p, re.IGNORECASE) for p in (
    rf"what\s+(?:{_HAVE}|is\s+there)\s+(?:about|on)\s+{_S}",
    rf"what\s+(?:do|does|did)\s+(?:the\s+)?books?\s+{_SAY}\s+(?:about|on|regarding)\s+{_S}",
    rf"what(?:'s|\s+is|\s+can\s+i\s+read)\s+(?:(?:said|written|there)\s+)?{_ON}\s+{_S}",
    rf"(?:(?:find|show|give|get|read)\s+)?(?:(?:me|us)\s+)?{_SOME}(?:passages?|quotes?|pages?|sections?)\s+(?:{_ON}|by|for|with)\s+{_S}",
))

# ── what is no book ──────────────────────────────────────────────────────────

_DAY = re.compile(r"\b(?:today|tonight|tomorrow|yesterday|(?:mon|tues|wednes|thurs|fri|satur|sun)days?|(?:this|next|last)\s+(?:week|month|year|weekend|morning|evening)"
                  r"|weekend|morning|afternoon|evening|o'?clock|calendars?|agendas?|schedules?|meetings?|appointments?|reminders?|events?)\b", re.IGNORECASE)
_NO_BOOK = re.compile(r"\b(?:news|newspapers?|menus?|letters?|e-?mails?|mails?|messages?|inbox|documents?|files?|web\s?sites?|web\s?pages?|sites?|pdf|contracts?"
                      r"|results?|notes|list|life|day)$", re.IGNORECASE)
_NOT_FIRST = re.compile(r"^(?:my|your|his|her|their|our|its|this|that|these|those|a|an|some|any|another|me|us|you|i|we|he|she|they|there|it|to)\b", re.IGNORECASE)
_VAGUE = re.compile(r"^(?:a|an|some|any|another|me|us|good|new|other|more|this|that|the|my|next|last)(?:\s+(?:good|new|nice|great|interesting|short|long))*$", re.IGNORECASE)
_PERSON = re.compile(r"^(?:doctor|dr|mr|mrs|ms|miss|sir|professor|prof|president|prime minister|pope|king|queen|saint|st|uncle|aunt|father|mother)\b\.?", re.IGNORECASE)
_IT = re.compile(r"(?:it|this|that|this\s+one|that\s+one|(?:the|this|that|the\s+same)\s+(?:e-?book|book|paper|article|report|one))", re.IGNORECASE)
_QUOTED = re.compile(r"[\"“”«'‘](.+)[\"“”»'’]")
_LEAD = re.compile(r"(?:(?:the|my|our|this|that|a)\s+)?(?:e-?book|book|textbook|paper)\s+(?:(?:is\s+)?(?:called|titled|entitled|named)\s+|with\s+the\s+title\s+)?(.+)", re.IGNORECASE)
_TAIL = re.compile(r"(?:(?:the|my|our)\s+)?(.+?)\s+(?:e-?book|book|textbook)", re.IGNORECASE)
_NOT_A_TITLE_YET = re.compile(r"(?:about|on|by|for|of|in|from|regarding|to|at|with|and|that|which)\b", re.IGNORECASE)
_TWO_FACTS = re.compile(r"(.+?),?\s+and\s+(?:who|when|how|what|which|in)\b.*\bit\b.*", re.IGNORECASE)
_LINKING = frozenset("a an and as at but by for from in into is not of on or the to with your vs via".split())


def looks_like_title(text: str) -> bool:
    """Three words or more, written as a title is. Two are as often a person or a place."""
    words = re.findall(r"[^\W_][\w'’]*", text)
    return (len(words) >= 3 and not text.isupper() and _PERSON.match(text) is None and _DAY.search(text) is None
            and all(w[0].isupper() or w[0].isdigit() or i and w in _LINKING for i, w in enumerate(words)))


def _named(text: str, sure: int, known: frozenset[str]) -> str | None:
    """The title in these words, "" for "it", or None when they name no book."""
    said = text.strip(" .,;:?!")
    if _IT.fullmatch(said):
        return ""
    called = False
    if m := _QUOTED.fullmatch(said):
        said, called = m[1], True
    elif (m := _LEAD.fullmatch(said)) and not _NOT_A_TITLE_YET.match(m[1]):
        said, called = m[1], True
    elif m := _TAIL.fullmatch(said):
        if _VAGUE.match(m[1]) or re.match(r"(?:a|an|some|any|another|me)\s", m[1]) or re.search(r"\b(?:my|our|the|a|this|that|your|of|in|on)$", m[1]):
            return None
        said, called = m[1], True
    elif _LEAD.fullmatch(said):
        return None
    if m := _QUOTED.fullmatch(said):
        said = m[1]
    said = said.strip(" .,;:?!")[:MAX_CHARS].strip()
    if not plain(said) or _VAGUE.match(said):
        return None
    if called or plain(said) in known:
        return said
    if sure == CALLED or sure == LOOKS and not looks_like_title(said):
        return None
    if not looks_like_title(said) and (_NOT_FIRST.match(said) or _NO_BOOK.search(said) or _DAY.search(said)):
        return None
    return said


def _subject(text: str) -> str:
    return text.strip(" .,;:?!\"“”")[:MAX_CHARS].strip()


def _author(text: str) -> str | None:
    said = _subject(text)
    words = said.split()
    bad = not 1 <= len(words) <= 6 or _DAY.search(said) or _NOT_FIRST.match(said) or re.search(r"\d", said) or words[0].lower() == "the"
    return None if bad else said


def _page(text: str) -> int | None:
    found = re.search(r"\d+", calc.digits_for_words(text.lower().strip()))
    return int(found[0]) if found else None


def _fits(forms, said: str) -> re.Match[str] | None:
    return next((m for form in forms if (m := form.fullmatch(said))), None)


# "What does Bookhound have about Seneca?" The recognizer writes it in several ways. "Booktown" is one of them, and a town in no such sentence.
_HOUND = r"(?:the\s+|my\s+)?book\s*-?\s*(?:hounds?|town|bound|hand|hount)"
_ITS_NAME = re.compile(rf"\b{_HOUND}\b", re.IGNORECASE)
_IT_HAS = re.compile(rf"\bwhat\s+(?:does|do|did|has|have|can)\s+{_HOUND}\s+(?:have|has|got|hold|contain|know|say|tell(?:\s+(?:me|us))?|find|offer|show(?:\s+(?:me|us))?)\s+(?:{_ON}|of)\s+(.+)", re.IGNORECASE)
_HAS_IT = re.compile(rf"\b(?:does|do|has|did|can)\s+{_HOUND}\s+(?:have|has|got|know|hold|contain|say|find)\b", re.IGNORECASE)
_ASK_IT = re.compile(rf"\b(?:ask|check|search|try|use|look\s+(?:in|into|through|up\s+in))\s+{_HOUND}\s+(?:for|about|on|and\s+(?:find|see|look\s+for))\s+(.+)", re.IGNORECASE)
_IN_IT = re.compile(rf"\b(?:in|on|from|at|with|through|inside|using)\s+{_HOUND}\b", re.IGNORECASE)
_A_TOWN = re.compile(r"\bbook\s*-?\s*town\b", re.IGNORECASE)


def _by_name(request: str) -> str:
    """The same question of "my library", so that the grammar below knows it. Words about the program itself stay as they are."""
    if _ITS_NAME.search(request) is None:
        return request
    for form in (_IT_HAS, _ASK_IT):
        if m := form.search(request):
            return f"what do I have about {m[1].strip(' .,?!')} in my library"
    if _A_TOWN.search(request):                 # "what's the weather in Booktown": there it may be one
        return request
    return _IN_IT.sub("in my library", _HAS_IT.sub("do I have", request)) + (" in my library" if _HAS_IT.search(request) else "")


# ── the whole ────────────────────────────────────────────────────────────────


def _bare(request: str) -> tuple[str, bool]:
    """The question without what surrounds it, and whether "in my library" was said."""
    said = " ".join(request.replace("’", "'").split()).strip(" .,?!")
    while (m := _OPENING.match(said)) and m.end():
        said = said[m.end():]
    while m := _CLOSING.search(said):
        said = said[:m.start()].strip(" .,?!")
    said = re.sub(r"^(?:if|whether)\s+(i|we)\s+(?:have|own)\b", r"do \1 have", said, flags=re.IGNORECASE)
    said = re.sub(r"\bits\s+(chapters|table of contents|authors?|summary)\b", r"\1 of it", said, flags=re.IGNORECASE)
    rest = _MINE.sub("", said, count=1).strip(" .,?!") if re.search(rf"\baccording\s+to\s+(?:my|our)\s+{_WHERE}", said, re.IGNORECASE) is None else said
    return rest, rest != said


def read(request: str, recent: Any = None, *, here: bool = False) -> Ask | None:
    """`recent`: what the last answer of this conversation was about (recent.py), when it was a moment ago."""
    if len(request) > MAX_ASKED:
        return None
    request = re.sub(r"[?.!]+(?= in my library$)", "", _by_name(request))
    if here:
        request = _DO_YOU.sub("do I have", _THE_LIBRARY.sub("my books", request))
    said, mine = _bare(request)
    if not said:
        return None
    if recent is not None and (following := _following(said, recent)) is not None:
        return following
    if here and not mine and _ANOTHER_TOOL.search(said):
        return None
    mine = mine or here
    if m := _fits(_PASSAGES, said) or mine and _fits(_PASSAGES_MINE, said):
        return _on(PASSAGES, m)
    if (ask := _one_book(said, mine, recent, here=here)) is not None:
        return ask
    if mine and (m := _IS_HERE.fullmatch(said)) and (title := _named(m["book"], ANY if _OUR.search(request) else LOOKS, frozenset())):
        return Ask(TITLE, book=title, yes_no=True)
    if m := _fits(_BY_AUTHOR, said) or mine and _fits(_BY_AUTHOR_MINE, said):
        if (author := _author(m["subject"])) is not None:
            return Ask(BY, subject=author, yes_no=bool(m.groupdict().get("yes")))
    if m := _fits(_ON_SUBJECT, said) or mine and _fits(_ON_SUBJECT_MINE, said):
        subject = _subject(m["subject"])
        if not mine and _DAY.fullmatch(re.sub(r"^the\s+", "", subject)):
            return None                             # "do I have a book on Friday"
        return _on(FIND, m)
    return _named_alone(said) if here else None


def _named_alone(said: str) -> Ask | None:
    """On the library's page: "do I have Dune", or a title or a subject with nothing around it."""
    if (m := _TITLE_FORM.fullmatch(said)) and (title := _named(m["book"], ANY, frozenset())):
        return Ask(TITLE, book=title, yes_no=re.match(rf"(?:{_HAVE}|is\s+there)\b", said, re.IGNORECASE) is not None)
    if len(said.split()) > MAX_ALONE or _IS_A_SENTENCE.match(said) or _DAY.search(said):
        return None
    if title := _named(said, CALLED, frozenset()) or looks_like_title(said) and said:
        return Ask(TITLE, book=title)
    return Ask(FIND, subject=_subject(said)) if telling(said) else None


def _on(kind: str, m: re.Match[str]) -> Ask | None:
    subject = _subject(m["subject"])
    return Ask(kind, subject=subject, yes_no=bool(m.groupdict().get("yes"))) if telling(subject) else None


def _sure(kind: str, sure: int, mine: bool, here: bool) -> int:
    """How sure the words have to be that they name a book. On the library's page a fact ("who wrote ...") is about one, and
    "find leadership" is still a subject."""
    if here and (kind in (AUTHOR, YEAR, LENGTH) or sure == LOOKS):
        return ANY
    return min(sure, LOOKS) if mine else sure


def _one_book(said: str, mine: bool, recent: Any, *, here: bool = False) -> Ask | None:
    known = frozenset(recent.titles) if recent is not None else frozenset()
    for kind, form, sure in _FORMS:
        m = form.fullmatch(said)
        if m is None:
            continue
        parts = m.groupdict()
        # "Find the ferry in my library" is a subject, "find AI-Powered Search in my library" a title.
        title = _named(parts.get("book") or parts.get("read") or "", _sure(kind, sure, mine, here), known)
        if title is None:
            continue
        document = None
        if title == "":
            document = recent.book if recent is not None else None
            if document is None:                    # no other form may take "it" for a title
                return None
            title = document["title"]
        if kind in (AUTHOR, YEAR, LENGTH) and (two := _TWO_FACTS.fullmatch(title)):
            kind, title = TITLE, _named(two[1], ANY, known) or two[1]       # which tells all of them
        ask = Ask(kind, book=title, document=document)
        if kind == PAGES:
            return _pages(ask, parts)
        if kind == WITHIN:
            subject = _subject(parts["subject"])
            return replace(ask, subject=subject) if plain(subject) else None
        return replace(ask, yes_no=re.match(rf"(?:{_HAVE}|is\s+there)\b", said, re.IGNORECASE) is not None) if kind == TITLE else ask
    return None


def _pages(ask: Ask, parts: Mapping[str, str | None]) -> Ask | None:
    if parts.get("end"):
        n = 1 if parts["end"].lower() == "first" else LAST_PAGE
        return replace(ask, first=n, last=n)
    first = _page(parts["first"] or "")
    last = _page(parts["last"]) if parts.get("last") else first
    return None if first is None or last is None else replace(ask, first=first, last=last)


# ── just after an answer ─────────────────────────────────────────────────────

_MORE = re.compile(r"(?:(?:show|give|read|find|get|list|see)\s+)?(?:(?:me|us)\s+)?(?:(?:some|a\s+few|the|any)\s+)?"
                   r"(?:more(?:\s+(?:books|ones|results|passages|of\s+(?:them|those|these)))?|next(?:\s+(?:ones?|books?|results?|passages?|few|two|three|five|ten))"
                   r"|others?|other\s+(?:ones|books)|rest)|(?:are|is)\s+there\s+(?:any\s+)?(?:more|others)|what\s+else(?:\s+(?:is\s+there|do\s+i\s+have))?|any(?:thing)?\s+(?:more|else|others)",
                   re.IGNORECASE)
_READ_ON = re.compile(r"(?:(?:read|show|open)\s+)?(?:(?:me|us)\s+)?(?:the\s+)?next\s+pages?|(?:read|go)\s+on|(?:keep|continue|go\s+on)\s+reading|continue|what\s+comes\s+next", re.IGNORECASE)
_THAT_PAGE = re.compile(r"(?:read|show|open)\s+(?:(?:me|us)\s+)?(?:that|this|the)\s+page(?:\s+(?:out|aloud))?", re.IGNORECASE)
_BARE_PAGE = re.compile(rf"(?:{_FETCH}|go\s+to\s+){_PAGE}", re.IGNORECASE)
_WHOSE = re.compile(r"who(?:'s|\s+is|\s+are)\s+the\s+(?:authors?|writers?)|(?:what|which)\s+chapters\s+are\s+there|how\s+many\s+pages(?:\s+are\s+there)?", re.IGNORECASE)


def _following(said: str, recent: Any) -> Ask | None:
    """The words that mean something only after an answer from the library."""
    if _READ_ON.fullmatch(said):
        return recent.more if recent.more is not None and recent.more.kind == PAGES else None
    if _MORE.fullmatch(said):
        return recent.more or Ask(NO_MORE)
    if recent.book is None:
        return None
    ask = Ask(PAGES, book=recent.book["title"], document=recent.book)
    if _THAT_PAGE.fullmatch(said):
        return replace(ask, first=recent.page, last=recent.page) if recent.page else None
    if m := _BARE_PAGE.fullmatch(said):
        return _pages(ask, m.groupdict())
    if _WHOSE.fullmatch(said):
        kind = AUTHOR if said.lower().startswith("who") else CHAPTERS if "chapter" in said.lower() else LENGTH
        return replace(ask, kind=kind)
    return None
