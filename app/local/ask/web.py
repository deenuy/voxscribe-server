"""The web for Ask (VOX-GOL-004): which words are sent, opening the pages that were found, and the part of a page that fits.

What leaves this machine, all of it shown in the steps of the answer:
    the search words   to the search provider (tools/web_search.py). They are made from what the person asks for now and from
                       their earlier requests to the web in this conversation, and from nothing else: not from what they keep,
                       what is remembered, or what they told about themselves. `clean` takes out their name, addresses and numbers
                       that could be a telephone's
    a request          to each site whose page is opened, as a browser would, without a cookie, a name or where it was found

A question goes to the web only when the person asked for the web, pressed an option that says so, or has a routine for it. After
a look at what they keep it is offered and not done (VOX-TLS: no words to the web after a private read without a yes).
A page is text from outside. It is quoted to the model as a passage, which can do nothing but be cited.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from app.local.ask import offline
from app.local.egress import gate
from app.local.people import People
from app.local.tools import searxncrawl
from app.local.url_fetcher import SSRFGuard

log = logging.getLogger("app.local.ask.web")

SOURCE, KIND, TOLD = "web_search", "web", "told"
TOOL = "search_web"
AGENT = "Mozilla/5.0 (compatible; personal-research-client)"      # a name without a person or a product
READ_S, MOST_BYTES, MOST_REDIRECTS = 7.0, 2_000_000, 4
LITTLE, MOST_BY_BROWSER = 400, 3         # characters that are no page; pages of one search that a browser is asked for
WINDOW = 1_300                  # characters of a page that go in as one passage
MOST_SEARCHES, QUERY_WORDS, QUERY_CHARS = 2, 14, 120
# A question asked in Ask (not a routine) reads fewer pages, each for less time, and gives shorter passages.
PAGES_EACH = 3                  # of one search: the pages that fit best, one of each site
QUICK_READ_S = 4.0              # a page that takes longer is told by its excerpt
QUICK_WINDOW = 1_100            # characters of a page that go in as one passage
TRANSPORT: httpx.AsyncBaseTransport | None = None               # a test puts its own here

# These answer a program with a sign-in page or not at all. Their excerpt is used as it came.
_CLOSED = ("linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "reddit.com", "indeed.com", "glassdoor.com", "ziprecruiter.com")

GENERAL = "This is general information and not advice for your case. Check it with a professional before you rely on it."
_NEEDS_CARE = re.compile(r"\b(?:visas?|immigration|green card|work permit|tax(?:es)?|legal|law(?:s|yer)?|contracts?|equity|medical|symptoms?|medication|dos(?:e|age)|diagnos\w+|invest\w*|mortgage|pension|insurance)\b", re.I)


def needs_care(question: str) -> bool:
    return _NEEDS_CARE.search(question) is not None


# ── the words that leave ─────────────────────────────────────────────────────

_MAIL = re.compile(r"\S+@\S+")
_LINK = re.compile(r"https?://\S+|www\.\S+", re.I)
_NUMBER = re.compile(r"\+?\d[\d\s().-]{6,}\d")


def clean(words: str, names: tuple[str, ...] = ()) -> str:
    """The search words without what tells who asks. Empty when nothing is left."""
    for pattern in (_MAIL, _LINK, _NUMBER):
        words = pattern.sub(" ", words)
    for name in names:
        if len(name) > 2:
            words = re.sub(rf"(?<!\w){re.escape(name)}(?:'s)?(?!\w)", " ", words, flags=re.I)
    words = re.sub(r"[\"“”|<>\[\]{}]", " ", words)
    return " ".join(words.split()[:QUERY_WORDS])[:QUERY_CHARS].strip(" ,.;:-?")


async def names_of(app) -> tuple[str, ...]:
    """The names of the person, which never go into a search. A profile that cannot be read ends the question: a search must not
    leave without this check."""
    p = await People.for_app(app).read()
    found = {x.strip() for x in (p.display_name, p.given_name, p.family_name) if x and x.strip()} if p else set()
    return tuple(sorted(found, key=len, reverse=True))


# ── a page ───────────────────────────────────────────────────────────────────


def key_of(url: str) -> str:
    """The same page twice is one: without its marks of campaigns, its fragment and a closing slash. A digest, so that a list of
    what was seen is no list of addresses."""
    p = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(p.query) if not re.match(r"(?:utm_|ref|src|source|fbclid|gclid|trk)", k, re.I)])
    plain = urlunsplit(("", (p.hostname or "").removeprefix("www."), p.path.rstrip("/"), query, ""))
    return hashlib.sha256(plain.encode()).hexdigest()[:32]


# "222 founding engineer jobs in San Francisco | Glassdoor": a page of links, not a find.
_COLLECTS = re.compile(r"\b\d[\d,.+]*\s+(?:\S+\s+){0,5}?(?:jobs|vacancies|openings|results|listings)\b|\b(?:jobs|vacancies|openings|careers)\b\s*(?:in|at|near|on|for|[,|-])\s*\S|^(?:browse|search|top \d+|best \d+|\d+ best)\b", re.I)


def only_collects(title: str) -> bool:
    return _COLLECTS.search(title) is not None


def site(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


_SKIP = frozenset("script style noscript template svg nav footer header aside form button select iframe".split())
_BLOCK = frozenset("p div section article main li ul ol h1 h2 h3 h4 h5 h6 tr table br hr blockquote pre dd dt".split())
_VOID = frozenset("br hr img input meta link source wbr".split())


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._inside: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag in _BLOCK:
            self.out.append("\n")
        if tag in _SKIP and tag not in _VOID:
            self._inside.append(tag)

    def handle_endtag(self, tag) -> None:
        if tag in _BLOCK:
            self.out.append("\n")
        if tag in self._inside:         # one that was left open ends with the one around it
            del self._inside[self._inside.index(tag):]

    def handle_data(self, data) -> None:
        if not self._inside:
            self.out.append(data)


def text_of(html: str) -> str:
    reader = _Text()
    try:
        reader.feed(html)
        reader.close()
    except Exception:  # noqa: BLE001 - a broken page gives what could be read of it
        pass
    lines = (" ".join(line.split()) for line in "".join(reader.out).split("\n"))
    return "\n".join(line for line in lines if line)


async def _open(client: httpx.AsyncClient, url: str, *, raw: bool = False) -> str:
    for _ in range(MOST_REDIRECTS + 1):
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname or p.port not in (None, 80, 443) or p.username:
            return ""
        if await asyncio.to_thread(SSRFGuard.is_blocked, p.hostname):
            return ""
        async with client.stream("GET", url) as reply:
            if reply.is_redirect:
                url = urljoin(url, reply.headers.get("location", ""))
                continue
            kind = reply.headers.get("content-type", "").split(";")[0].strip().lower()
            if reply.status_code != 200 or kind not in ("text/html", "application/xhtml+xml", "text/plain"):
                return ""
            got = bytearray()
            async for piece in reply.aiter_bytes():
                got += piece
                if len(got) > MOST_BYTES:
                    break
            words = bytes(got).decode(reply.charset_encoding or "utf-8", errors="replace")
            return text_of(words) if kind != "text/plain" and not raw else words
    return ""


async def read(url: str, seconds: float = READ_S, *, raw: bool = False) -> str:
    """The words of a page, or nothing: it is then told by its excerpt. Every address on the way is one of the open internet.
    `raw`: the page as it was sent, for a reader of the data in it (routines/jobposting.py)."""
    if _closed(url):
        return ""
    try:
        async with asyncio.timeout(seconds):
            async with gate.client(gate.PAGE, timeout=seconds, transport=TRANSPORT, follow_redirects=False, trust_env=False,
                                         headers={"User-Agent": AGENT, "Accept": "text/html,text/plain;q=0.9", "Accept-Language": "en"}) as client:
                return await _open(client, url, raw=raw)
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, UnicodeError, LookupError, ValueError) as exc:
        log.info("ask: a page was not read error=%s", type(exc).__name__)
        return ""


async def read_all(urls: list[str], *, quick: bool = False) -> list[str]:
    """The words of each page, in the same order. First without a browser, which takes a second. What that could not read, because a script
    builds the page, goes to searxNcrawl, whose browser takes longer. A page that neither can read is told by its excerpt.
    `quick` (a question asked in Ask): a page that takes longer than QUICK_READ_S is told by its excerpt, and the browser is asked only
    when no page could be read. It is then waited for: one that is left alone goes on by itself, and enough of them block the reader."""
    pages = await asyncio.gather(*(read(url, QUICK_READ_S if quick else READ_S) for url in urls))
    if quick and any(pages):
        return pages
    left = [url for url, text in zip(urls, pages, strict=True) if len(text) < LITTLE and not _closed(url)]
    safe = [url for url, blocked in zip(left, await asyncio.gather(*(asyncio.to_thread(_not_open, url) for url in left)), strict=True) if not blocked]
    more = await searxncrawl.read(safe[:MOST_BY_BROWSER])
    return [more.get(url) or text for url, text in zip(urls, pages, strict=True)]


def _closed(url: str) -> bool:
    return any(site(url) == host or site(url).endswith(f".{host}") for host in _CLOSED)


def _not_open(url: str) -> bool:
    p = urlsplit(url)
    return p.scheme not in ("http", "https") or not p.hostname or p.port not in (None, 80, 443) or bool(p.username) or SSRFGuard.is_blocked(p.hostname)


def fit(rows: list[tuple[str, str, str]], words: str, most: int) -> list[tuple[str, str, str]]:
    """The results that fit the words best, at most one of each site. One that only collects links or whose site does not answer a program
    comes after all others: its excerpt is better than nothing. On a tie the order of the search stays."""
    wanted = set(offline.terms(words))
    ranked = sorted(enumerate(rows), key=lambda x: (_closed(x[1][1]) or only_collects(x[1][0]), -len(wanted & set(offline.terms(f"{x[1][0]} {x[1][2]}"))), x[0]))
    picked, sites = [], set()
    for _, row in ranked:
        url = row[1]
        if site(url) in sites or len(picked) >= 2 and (_closed(url) or only_collects(row[0])):
            continue
        sites.add(site(url))
        picked.append(row)
        if len(picked) == most:
            break
    return picked


def best(text: str, words: str, most: int = 1, size: int = WINDOW) -> list[str]:
    """The parts of a page that have most of the words, in the order of the page."""
    wanted, windows, now = set(offline.terms(words)), [], ""
    for line in text.split("\n"):
        while len(line) > size:
            line, rest = line[:size], line[size:]
            windows.append(line)
            line = rest
        if len(now) + len(line) > size and now:
            windows.append(now)
            now = ""
        now = f"{now}\n{line}".strip()
    if now:
        windows.append(now)
    score = [len(wanted & set(offline.terms(w))) + min(len(w), size) / (10 * size) for w in windows]
    picked = sorted(sorted(range(len(windows)), key=lambda i: -score[i])[:most])
    return [windows[i] for i in picked if score[i] >= 1 and len(windows[i]) > 120]


_OF_THEMSELVES = re.compile(r"\b(?:i am|i'm|i have|i've|i was|i work|i live|i run|i want|i will|i'd like|i would like|my (?:background|goal|aim|dream|company|team|job|role|work|field|experience))\b", re.I)


def _themselves(text: str) -> str:
    """Of a request for work only the sentences that tell of the person. "Add Slack alerts" is about a document, and turned up as advice in the next one."""
    return " ".join(x for x in re.split(r"(?<=[.!?])\s+", text) if _OF_THEMSELVES.search(x.replace("’", "'")))


def said_in(runs: list[dict]) -> str:
    """What the person told about themselves and their goal in this conversation: what they typed, and never an answer."""
    told = [r["question"] if r["intent"] == "goal" else _themselves(r["question"]) for r in runs if r.get("routineId") is None and (r["intent"] == "goal" or r["intent"] == "work" and r.get("workId"))]
    return "\n".join(t for t in told if len(t.split()) >= 8)[-3_000:]
