"""Films and series: what comes out this week and next, in cinemas and on the services, for the person's countries.

    asks(text)      is this a question about what is new to watch, and for which days and kinds. A rule, no model
    told(app, ...)  the answer from what is kept: three titles with one reason each for the voice, and the whole list for
                    the chat. None when nothing fresh enough is kept: the turn then looks it up like anything else
    refresh(app)    brings the feed up to date: from TMDB with the operator's key (tmdb.py), else from a web search for each
                    country whose titles the local model lists and code checks against the results

Nothing is invented. A title, a day or a service is said only when a row holds it; a row from the web search has no day,
because a search result seldom states one that can be trusted, and its title is kept only when a result writes it out.
No plot is told. What leaves the device is in tmdb.py; the web search sends a country and the month.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from app.local import cause
from app.local.agents.models import ModelFailed
from app.local.ask import prompts
from app.local.ask.models import TASK, Models
from app.local.context import device_zone, zone
from app.local.feeds import tmdb
from app.local.feeds.items import COUNTRIES, Item, Items, Prefs, age_s
from app.local.tools import web_search
from app.local.tools.network import network_decision, product_mode

log = logging.getLogger(__name__)

FEED = "movies"
TTL_S = 24 * 3600           # after this it is brought again
KEPT_S = 8 * 24 * 3600      # after this it is not told any more
BACK_DAYS, AHEAD_DAYS = 7, 14
SPOKEN = 3
MOOD = "films.mood"         # the slot a lookup asks about (app/local/turns/bridge.py)
MOOD_S = 12 * 3600          # a mood is for tonight
DIGEST_S = 45.0
KEY_HINT = "For days and services, add a TMDB key: VOXSCRIBE_TMDB_KEY in the engine's settings file."
CREDIT = "This uses the TMDB API and is not endorsed or certified by TMDB."

_WHAT = r"(?:movies?|films?|series|shows?)"
_ASKS = re.compile(
    rf"\b(?:what|which|any|anything)\b[^.?!]*\b{_WHAT}\b[^.?!]*\b(?:out|releas\w*|coming|new|opening|opens?|playing|streaming|friday|week(?:end)?|tonight|theat\w+|cinemas?)\b"
    rf"|\b(?:new|latest|upcoming|this week'?s|friday'?s?)\s+(?:\w+\s+)?{_WHAT}\b"
    r"|\b(?:movie|film|ott|streaming|theat\w+|cinema)\s+releases?\b"
    r"|\bwhat(?:'s| is)\s+(?:new|out|coming)\b[^.?!]*\b(?:netflix|prime|streaming|ott|theat\w+|cinemas?|to watch)\b"
    r"|\bwhat\s+(?:should|can|could)\s+(?:i|we)\s+watch\b", re.I)
_NOT = re.compile(r"\b(?:who|when|why|did|directed|director|starring|cast|plot|reviews?|remind\w*|recording|meeting|calendar|book)\b", re.I)
_NEXT = re.compile(r"\bnext (?:week|friday|weekend)\b", re.I)
_FRIDAY = re.compile(r"\bfriday\b", re.I)
_SERIES = re.compile(r"\b(?:series|shows?|tv)\b", re.I)
_FILMS = re.compile(r"\b(?:movies?|films?)\b", re.I)
_HOME = re.compile(r"\b(?:ott|stream\w*|netflix|prime|disney|hotstar|online|at home)\b", re.I)
_CINEMA = re.compile(r"\b(?:theat\w+|cinemas?|big screen)\b", re.I)            # a Friday is the day for services too
_MOODS = {
    "light": ("comedy", "family", "animation", "romance"), "funny": ("comedy",), "comedy": ("comedy",), "thriller": ("thriller", "crime", "mystery"),
    "action": ("action", "adventure"), "drama": ("drama",), "scary": ("horror",), "horror": ("horror",), "romantic": ("romance",), "romance": ("romance",),
    "family": ("family", "animation"), "kids": ("family", "animation"), "sci-fi": ("science fiction",), "science": ("science fiction",),
    "documentary": ("documentary",), "crime": ("crime",), "mystery": ("mystery",), "animated": ("animation",), "fantasy": ("fantasy",),
}
_HEADS = (("theatrical", "In cinemas"), ("digital", "New to stream"), ("tv", "New series"))
_COUNT = {1: "One", 2: "Two", 3: "Three"}


@dataclass(frozen=True)
class Asked:
    first: date
    last: date
    label: str                      # "this week" or "next week"
    kinds: tuple[str, ...]


@dataclass(frozen=True)
class Told:
    sentences: list[str]            # for the voice
    full: str                       # for the chat, as Markdown
    titles: int
    age_s: float
    source: str


@dataclass
class _Title:
    item_id: str
    title: str
    genres: tuple[str, ...]
    rating: float | None
    url: str
    rows: dict[str, Item] = field(default_factory=dict)        # country -> its row


def on(app) -> bool:
    """Feeds are the personal product's, behind their switch (VOXSCRIBE_FEEDS)."""
    settings = getattr(getattr(app, "state", None), "settings", None)
    return bool(getattr(settings, "feeds", False)) and product_mode(app) == "personal"


def asks(text: str, today: date) -> Asked | None:
    if not _ASKS.search(text) or _NOT.search(text):
        return None
    monday, label = today - timedelta(days=today.weekday()), "this week"
    if _NEXT.search(text):
        monday, label = monday + timedelta(days=7), "next week"
    elif _FRIDAY.search(text) and today.weekday() > 4:          # said on a weekend: the Friday that comes
        monday, label = monday + timedelta(days=7), "next week"
    series, home, cinema = bool(_SERIES.search(text)), bool(_HOME.search(text)), bool(_CINEMA.search(text))
    if cinema and not home and not series:
        kinds: tuple[str, ...] = ("theatrical",)
    elif series and not _FILMS.search(text):
        kinds = ("tv",)
    elif home or series:
        kinds = ("digital", "tv")
    else:
        kinds = ("theatrical", "digital", "tv")
    return Asked(monday, monday + timedelta(days=6), label, kinds)


def wants_web(app, text: str) -> bool:
    """A question about what is new to watch, which nothing that is kept answers: the web is asked, and no model from its memory."""
    return on(app) and asks(text, today_of(app)) is not None


def today_of(app, now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(zone(device_zone(app.state.settings))).date()


# ── the answer, from what is kept ────────────────────────────────────────────

def _liked(prefs: Prefs, mood: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(the kinds of film of tonight's mood, those the person follows)."""
    words = re.findall(r"[a-z-]+", mood.lower())
    tonight = [g for w in words for g in _MOODS.get(w, (w,) if len(w) > 3 else ())]
    return tuple(dict.fromkeys(tonight)), prefs.genres


def _fits(genre: str, liked: tuple[str, ...]) -> bool:
    return any(want == genre or want in genre for want in liked)


def _score(t: _Title, tonight: tuple[str, ...], follows: tuple[str, ...]) -> float:
    score = (t.rating if t.rating is not None else 5.5) / 10 + 0.15 * len(t.rows)
    score += 2.0 * sum(1 for g in t.genres if _fits(g, tonight)) + 1.0 * sum(1 for g in t.genres if _fits(g, follows))
    return score + (0.2 if any(r.release_date for r in t.rows.values()) else 0.0)


def _joined(rows: list[Item], prefs: Prefs, kinds: tuple[str, ...]) -> list[_Title]:
    titles: dict[str, _Title] = {}
    for row in rows:
        if row.kind not in kinds or row.region not in prefs.regions:
            continue
        if prefs.languages and row.language and row.language.lower() not in prefs.languages:
            continue
        t = titles.setdefault(row.item_id, _Title(row.item_id, row.title, row.genres, row.rating, row.source_url))
        t.rows[row.region] = row
    found = list(titles.values())
    if prefs.providers:                 # on the person's services first; when none of them has anything, all are told
        mine = [t for t in found if any(r.kind == "theatrical" or _on_mine(r, prefs) for r in t.rows.values())]
        found = mine or found
    return found


def _on_mine(row: Item, prefs: Prefs) -> bool:
    return any(want.lower() in have.lower() for want in prefs.providers for have in row.providers)


def _picks(titles: list[_Title], prefs: Prefs, tonight: tuple[str, ...], follows: tuple[str, ...]) -> list[_Title]:
    """The best three, with one from each of the person's countries when that country has any."""
    ranked = sorted(titles, key=lambda t: (-_score(t, tonight, follows), t.title))
    picks = ranked[:SPOKEN]
    for region in prefs.regions:
        if any(region in t.rows for t in picks) or (best := next((t for t in ranked if region in t.rows), None)) is None:
            continue
        covered = {r for t in picks for r in t.rows if r in prefs.regions}
        for old in reversed(picks):
            rest = [t for t in picks if t is not old] + [best]
            if covered <= {r for t in rest for r in t.rows}:
                picks = sorted(rest, key=lambda t: (-_score(t, tonight, follows), t.title))
                break
    return picks


def _day_words(day: date | None, today: date) -> str:
    if day is None:
        return ""
    ahead = (day - today).days
    if ahead == 0:
        return "today"
    if 0 < ahead < 7:
        return f"{day:%A}"
    if -7 < ahead < 0:
        return f"since {day:%A}"
    return f"on {day:%B} {day.day}"


def _where(t: _Title, prefs: Prefs, today: date) -> str:
    """Where and when, with the country only when it matters: when the days or the services differ, or one country has it."""
    groups: dict[tuple[str, str], list[str]] = {}
    for region in prefs.regions:
        if (row := t.rows.get(region)) is None:
            continue
        when = _day_words(row.release_date, today)
        place = "in cinemas" if row.kind == "theatrical" else f"on {' and '.join(row.providers[:2])}" if row.providers else "streaming"
        groups.setdefault((place, when), []).append(COUNTRIES.get(region, region))
    everywhere = len(groups) == 1 and sum(len(c) for c in groups.values()) == len(prefs.regions)
    said = []
    for (place, when), countries in groups.items():
        text = " ".join(x for x in (place, when) if x)
        said.append(text if everywhere or len(prefs.regions) == 1 else f"{text} in {_listed(countries)}")
    return ", ".join(said)


def _listed(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _reason(t: _Title, tonight: tuple[str, ...], follows: tuple[str, ...]) -> str:
    for liked, tail in ((tonight, ", as you wanted"), (follows, ", which you follow")):
        if (genre := next((g for g in t.genres if _fits(g, liked)), None)) is not None:
            return f"{_a(genre)}{tail}"
    if t.rating is not None and t.rating >= 7.5:
        return f"rated {t.rating:g} out of ten"
    return _a(t.genres[0]) if t.genres else ""


def _a(word: str) -> str:
    return f"{'an' if word[:1] in 'aeiou' else 'a'} {word}"


def _ago(seconds: float) -> str:
    hours = seconds / 3600
    if hours < 1.5:
        return "an hour ago"
    if hours < 36:
        return f"{round(hours)} hours ago"
    return f"{round(hours / 24)} days ago"


def _full(titles: list[_Title], asked: Asked, prefs: Prefs, today: date, source: str, age: float) -> str:
    lines = [f"**New {asked.label}** ({asked.first.day} {asked.first:%B} to {asked.last.day} {asked.last:%B})"]
    for kind, head in _HEADS:
        mine = sorted((t for t in titles if any(r.kind == kind for r in t.rows.values())), key=lambda t: t.title)
        if not mine:
            continue
        lines += ["", f"**{head}**"]
        for t in mine:
            parts = [f"[{t.title}]({t.url})" if t.url.startswith("https://") else t.title, _where(t, prefs, today), ", ".join(t.genres[:3]),
                     f"{t.rating:g}/10" if t.rating is not None else ""]
            lines.append("- " + " · ".join(p for p in parts if p))
    lines += ["", f"From TMDB, brought {_ago(age)}. {CREDIT}" if source == "tmdb" else f"From a web search, made {_ago(age)}: no days are known. {KEY_HINT}"]
    return "\n".join(lines)


async def told(app, text: str, *, now: datetime | None = None, in_chat: bool = True) -> Told | None:
    """The answer from what is kept, or None: these words ask something else, or nothing fresh enough is kept."""
    if not on(app):
        return None
    today = today_of(app, now)
    if (asked := asks(text, today)) is None:
        return None
    store = Items.for_app(app)
    state = await store.state(FEED)
    age = age_s(state, now)
    if age is None or age > KEPT_S:
        log.info("feeds: nothing kept feed=%s", FEED)
        refresh_soon(app)
        return None
    prefs, slot = await store.prefs(), await store.slot(MOOD)
    undated = state.source != "tmdb" and asked.label == "this week"        # a web search says "new this week" and no day
    titles = _joined(await store.between(FEED, asked.first, asked.last, undated=undated), prefs, asked.kinds)
    if age > TTL_S:
        refresh_soon(app)
    if not titles:
        log.info("feeds: kept, but nothing for these days feed=%s age_s=%d", FEED, age)
        return None
    fresh = slot.answered_at is not None and (now or datetime.now(UTC)) - slot.answered_at < timedelta(seconds=MOOD_S)
    tonight, follows = _liked(prefs, slot.answer if fresh else "")
    picks = _picks(titles, prefs, tonight, follows)
    lead = f"{_COUNT.get(len(picks), 'Some')} for {asked.label}."
    if state.source != "tmdb":
        lead = f"From a web search {_ago(age)}: {lead[0].lower()}{lead[1:]}"
    elif age > TTL_S:
        lead = f"From what I fetched {_ago(age)}: {lead[0].lower()}{lead[1:]}"
    sentences = [lead]
    for t in picks:
        tail = ", ".join(x for x in (_reason(t, tonight, follows), _where(t, prefs, today)) if x)
        sentences.append(f"{t.title}: {tail}." if tail else f"{t.title}.")
    if in_chat and len(titles) > len(picks):
        sentences.append("The whole list is in the chat.")
    log.info("feeds: answered from what is kept feed=%s age_s=%d titles=%d source=%s", FEED, age, len(titles), state.source or "none")
    return Told(sentences, _full(titles, asked, prefs, today, state.source, age), len(titles), age, state.source)


async def typed(app, text: str) -> list[str] | None:
    """The same for a question that was typed: the three, and the whole list under them."""
    found = await told(app, text, in_chat=False)
    return None if found is None else [" ".join(found.sentences) + "\n\n" + found.full]


# ── bringing it up to date ───────────────────────────────────────────────────

_LOCKS: dict[str | None, asyncio.Lock] = {}


def refresh_soon(app) -> None:
    """Beside the turn: the person does not wait for it. Started inside the turn, so it is in the person's scope."""
    held = getattr(app.state, "feed_jobs", None)
    if held is None:
        held = app.state.feed_jobs = set()
    if any(not job.done() for job in held):
        return
    job = asyncio.get_running_loop().create_task(refresh(app), name="feeds-refresh")
    held.add(job)
    job.add_done_callback(held.discard)


async def refresh(app, *, now: datetime | None = None) -> int:
    """The feed as it is now, for the person in scope. How many rows were kept; 0 when nothing could be brought, and what
    was kept before stays. Never raises: a feed that cannot be brought costs no turn."""
    from app.local import tenancy

    lock = _LOCKS.setdefault(tenancy.current_tenant(), asyncio.Lock())
    if lock.locked():
        return 0
    async with lock:
        store = Items.for_app(app)
        try:
            if not (await network_decision(app, pool=app.state.store.pool)).allowed:
                await store.failed(FEED, "network_not_allowed")
                return 0
            prefs, today = await store.prefs(), today_of(app, now)
            key = (getattr(app.state.settings, "tmdb_key", "") or "").strip()
            if key:
                try:
                    with cause.because(cause.FEED, FEED):
                        items = await tmdb.fetch(key, prefs, today - timedelta(days=BACK_DAYS), today + timedelta(days=AHEAD_DAYS))
                except tmdb.Failed as exc:
                    log.warning("feeds: tmdb failed code=%s", exc.code)
                    await store.failed(FEED, exc.code)
                    return 0
                kept = await store.put(FEED, items, source="tmdb")
                # TMDB says where a title can be watched now. What a service announces for the coming days is in the news only.
                kept += await store.add(FEED, await _digest(app, prefs, today, cinemas=False, known={i.title.casefold() for i in items}))
                return kept
            items = await _digest(app, prefs, today, cinemas=True) + await _digest(app, prefs, today, cinemas=False)
            if not items:
                await store.failed(FEED, "web_search_gave_nothing")
                return 0
            return await store.put(FEED, _once(items), source="web")
        except Exception as exc:  # noqa: BLE001 - see above
            log.warning("feeds: not brought up to date feed=%s error=%s", FEED, type(exc).__name__)
            return 0


def _once(items: list[Item]) -> list[Item]:
    return list({(i.item_id, i.region): i for i in items}.values())


async def _digest(app, prefs: Prefs, today: date, *, cinemas: bool, known: frozenset[str] | set[str] = frozenset()) -> list[Item]:
    """What a web search names as new this week, one search for each country and one after the other: the search service
    is small. The local model lists the titles; a title is kept only when a result writes it out, and a service only
    when the same result names it."""
    from app.local.voice import replying

    models, items = Models(app, feature="watch"), []
    for region in prefs.regions:
        country = COUNTRIES.get(region, region).removeprefix("the ")
        services = " ".join(prefs.providers[:3])
        query = (f"new movies in theaters this week {today:%B %Y} {country}" if cinemas
                 else f"new movies and series streaming this week {today:%B %Y} {country} {services}".strip())
        with cause.because(cause.FEED, FEED):
            found = await web_search.search(query)
        rows = getattr(found, "rows", ())
        if not rows:
            continue
        await replying.quiet(app, for_s=10, at_most_s=120)             # a spoken reply goes first on the local model
        passages = "\n".join(f"[{n}] {title}: {text}" for n, (title, _url, text) in enumerate(rows, 1))
        try:
            listed = await models.ask("films", f"{prompts.get('films')}{TASK}Country: {country}.", passages=passages, timeout_s=DIGEST_S, patient=False)
        except ModelFailed as exc:
            log.info("feeds: the titles of a web search were not listed code=%s", exc)
            continue
        for line in listed.splitlines()[:12]:
            title, _, rest = (part.strip() for part in line.partition("|"))
            what, _, service = (part.strip() for part in rest.partition("|"))
            title = " ".join(title.strip("-*•\"' ").split())
            if not 2 <= len(title) <= 80 or title.upper() == "NONE" or title.casefold() in known:
                continue
            row = next(((t, u, x) for t, u, x in rows if title.casefold() in f"{t} {x}".casefold()), None)
            if row is None:
                continue                # no result writes this title: the model's own, and left out
            named = service if service not in ("", "-") and service.casefold() in f"{row[0]} {row[2]}".casefold() else ""
            kind = "theatrical" if cinemas else "tv" if what.lower().startswith("series") else "digital"
            slug = re.sub(r"[^a-z0-9]+", "-", title.casefold()).strip("-")
            items.append(Item(item_id=f"web:{slug}", title=title, kind=kind, region=region, providers=(named,) if named else (),
                              source_url=row[1] if row[1].startswith("https://") else ""))
    log.info("feeds: web search titles=%d cinemas=%s countries=%d", len(items), cinemas, len(prefs.regions))
    return _once(items)
