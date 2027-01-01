"""Where a watch looks, and fetching it (VOX-WCH-003). No key, no account, no payment, no contact address.

    gdelt       GDELT's search over the news of the world, a request with the words of the subject and the event. Its terms allow any
                use without a fee when it is named (as the Registry of Open Data on AWS quotes them); it asks for one request every
                five seconds at most, is slow (12 to 18 seconds measured), and says "too many" now and then also to one that asks once
                a minute. It is then asked again after two minutes
    npr         NPR's own feed of business news, "for personal use only" by its own words. Nothing of the watch leaves for it: the
                feed is the same for everyone, and it is compared here
    own         an address of news that the person gave for this watch: the company's own page. A source of record

Left out, because their words do not allow this or ask for what is not given:
    Google News and Bing News feeds   only for showing results in a feed reader; Google's robots.txt closes the search as well
    PR Newswire                       no automated access. GlobeNewswire refuses it
    SEC EDGAR                         free, but asks every program to name a contact address in each request. Only with the owner's yes
The operator can name others (VOXSCRIBE_WATCH_FEEDS). What a feed says is data: it is compared, judged and shown, never obeyed.

One request at a time goes to a host, and never two within its pause. A feed is fetched once for all watches in FRESH.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from ipaddress import ip_address
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from app.local.egress import gate
from app.local.responsibilities import events as ev
from app.local.responsibilities.store import Watch
from app.local.url_fetcher import SSRFGuard

SEARCH, FEED = "search", "feed"
OWN = "own"
AGENT = "news-watch-client"             # a name without a person or a product
MAX_BODY = 3 * 1024 * 1024
TIMEOUT_S = 28.0
QUEUE_S = 30.0                          # behind the looks of other watches at the same host
BUSY = "busy"
FRESH_S = 240.0
LEAST_BETWEEN = timedelta(minutes=5)    # two looks of one watch at a source outside this machine
BACK = timedelta(days=14)               # how far the first look goes back

TRANSPORT: httpx.AsyncBaseTransport | None = None       # a test puts its own here


@dataclass(frozen=True)
class Source:
    id: str
    name: str                           # as it is said
    kind: str
    url: str
    record: bool = False                # what it says of the subject is said by the subject itself
    pause_s: float = 1.0                # between two requests to its host
    busy_s: float | None = None         # when it says "too many" and names no time: how long it is left alone

    @property
    def here(self) -> bool:
        """On this machine: an invented feed of a test or of the operator."""
        return _here(self.url)


@dataclass(frozen=True)
class Item:
    title: str
    url: str
    publisher: str
    published_at: datetime | None
    text: str = ""


class SourceFailed(Exception):
    """No answer that can be used. A code, and when the source asked to be left alone until."""

    def __init__(self, code: str, wait_s: float | None = None) -> None:
        super().__init__(code)
        self.code, self.wait_s = code, wait_s


BUILT_IN = {
    "gdelt": Source("gdelt", "GDELT's search of the world's news", SEARCH, "https://api.gdeltproject.org/api/v2/doc/doc", pause_s=6.0,
                    busy_s=120.0),
    "npr": Source("npr", "NPR's business news", FEED, "https://feeds.npr.org/1006/rss.xml"),
}


def _here(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def usual(app) -> tuple[Source, ...]:
    """Where every watch looks."""
    settings = app.state.settings
    named = [BUILT_IN[x] for x in settings.watch_sources if x in BUILT_IN]
    return (*named, *(Source(f"feed-{n}", name, FEED, url, record) for n, (name, url, record) in enumerate(settings.watch_feeds, 1)))


def for_watch(app, w: Watch) -> tuple[Source, ...]:
    return (*usual(app), *([Source(OWN, "the company's own page that you gave me", FEED, w.feed, True)] if w.feed else ()))


def query(w: Watch) -> str:
    """All that leaves this machine for a watch: the subject and the event."""
    words = ev.search_words(w.event, w.event_words)
    either = f" ({' OR '.join(words)})" if len(words) > 1 else f" {words[0]}" if words else ""
    return f'"{ev.plain(ev.bare(w.subject))}"{either} sourcelang:english'


# ── one request at a time ────────────────────────────────────────────────────


@dataclass
class _Host:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last: float = 0.0


_hosts: dict[str, _Host] = {}
_kept: dict[str, tuple[float, list[Item]]] = {}


async def fetch(source: Source, w: Watch, since: datetime | None, now: datetime) -> list[Item]:
    """What it has now, the newest first or in its own order. Raises SourceFailed."""
    host = _hosts.setdefault(urlsplit(source.url).hostname or "", _Host())
    try:
        await asyncio.wait_for(host.lock.acquire(), QUEUE_S)
    except TimeoutError:
        raise SourceFailed(BUSY, 30) from None
    try:
        if source.kind == FEED and not source.here and (kept := _kept.get(source.url)) is not None and time.monotonic() - kept[0] < FRESH_S:
            return kept[1]
        if not source.here and (wait := host.last + source.pause_s - time.monotonic()) > 0:
            await asyncio.sleep(wait)
        try:
            body = await _get(source, _params(w, since, now) if source.kind == SEARCH else None)
        finally:
            host.last = time.monotonic()
        items = await asyncio.to_thread(found_in, body) if source.kind == SEARCH else await asyncio.to_thread(feed, body, source.name)
        if source.kind == FEED:
            _kept[source.url] = (time.monotonic(), items)
        return items
    finally:
        host.lock.release()


def _params(w: Watch, since: datetime | None, now: datetime) -> dict:
    back = BACK if since is None else min(BACK, max(now - since + timedelta(hours=6), timedelta(hours=24)))
    return {"query": query(w), "mode": "artlist", "format": "json", "maxrecords": 75, "sort": "datedesc", "timespan": f"{int(back.total_seconds() // 3600)}h"}


async def _get(source: Source, params: dict | None) -> bytes:
    url = source.url
    try:
        async with gate.client(gate.NEWS, timeout=TIMEOUT_S, transport=TRANSPORT, trust_env=False, headers={"User-Agent": AGENT}) as client:
            for _ in range(4):
                if not source.here and (urlsplit(url).scheme != "https" and source.id != OWN or await asyncio.to_thread(SSRFGuard.is_blocked, urlsplit(url).hostname or "")):
                    raise SourceFailed("not_allowed")       # also where it was sent on to
                async with client.stream("GET", url, params=params) as answer:
                    if answer.is_redirect:
                        url, params = str(answer.next_request.url), None
                        if source.here and not _here(url):
                            raise SourceFailed("not_allowed")
                        continue
                    if answer.status_code != 200:
                        raise SourceFailed(f"status_{answer.status_code}", _wait(answer.headers.get("retry-after")) or (source.busy_s if answer.status_code == 429 else None))
                    body = bytearray()
                    async for part in answer.aiter_bytes():
                        body += part
                        if len(body) > MAX_BODY:
                            raise SourceFailed("too_large")
                    return bytes(body)
        raise SourceFailed("sent_around")
    except httpx.TimeoutException:
        raise SourceFailed("timed_out") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise SourceFailed("unreachable") from None


def _wait(header: str | None) -> float | None:
    return min(float(header), 86400.0) if header and header.strip().isdigit() else None


# ── reading what came ────────────────────────────────────────────────────────


def _text(raw: str | None, most: int) -> str:
    """Words without markup, on one line."""
    bare = re.sub(r"<[^>]{0,2000}>", " ", html.unescape(raw or ""))
    return " ".join("".join(c if c.isprintable() else " " for c in html.unescape(bare)).split())[:most]


def _link(raw: str | None) -> str:
    url = (raw or "").strip()
    return url if len(url) <= 2000 and urlsplit(url).scheme in ("http", "https") and urlsplit(url).hostname else ""


def _when(raw: str | None) -> datetime | None:
    raw = (raw or "").strip()
    try:
        at = datetime.fromisoformat(raw) if re.match(r"\d{4}-?\d\d", raw) else parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC)


def feed(body: bytes, publisher: str) -> list[Item]:
    """RSS or Atom. One with its own declarations is refused: they can make a small file enormous."""
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise SourceFailed("bad_answer")
    try:
        root = ElementTree.fromstring(body)
    except (ElementTree.ParseError, ValueError, LookupError):
        raise SourceFailed("bad_answer") from None
    if _tag(root) not in ("rss", "RDF", "feed"):
        raise SourceFailed("bad_answer")
    items = []
    for entry in (e for e in root.iter() if _tag(e) in ("item", "entry")):
        has: dict[str, str] = {}
        for child in entry:
            name, value = _tag(child), child.text or ("".join(child.itertext()) if len(child) else "")
            if name == "link" and child.get("href") and child.get("rel", "alternate") == "alternate":
                value = child.get("href")
            if value and name not in has:
                has[name] = value
        title, url = _text(has.get("title"), 300), _link(has.get("link")) or _link(has.get("guid"))
        if title and url:
            items.append(Item(title, url, _text(has.get("source"), 80) or publisher, _when(has.get("pubDate") or has.get("published") or has.get("updated") or has.get("date")),
                              _text(has.get("encoded") or has.get("description") or has.get("summary") or has.get("content"), 1500)))
    return items


def _tag(element) -> str:
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


def found_in(body: bytes) -> list[Item]:
    """GDELT's answer: addresses and titles, no text. Without a match it is an empty object."""
    try:
        answer = json.loads(body)
        rows = answer.get("articles", [])
        found = [Item(_text(re.sub(r"\s+([,.:;?!'’])", r"\1", str(r["title"])), 300), _link(r["url"]), _text(r["domain"], 80), _when(r.get("seendate"))) for r in rows]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SourceFailed("bad_answer") from None      # it says in words what it did not like
    return [x for x in found if x.title and x.url]


def names(sources: Sequence[Source]) -> str:
    said = [s.name for s in sources]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}" if said else ""
