"""The work of one time of a routine that researches (VOX-GOL-005). Behind a switch (VOXSCRIBE_RESEARCH_ROUTINES), personal product only.

    plan        the searches of the routine, each for the web and for one job board, which is another one the next time
    gather      what the searches found, and the open postings of boards that are named
    dedupe      what was told or looked at before is left out
    verify      each one is opened now: a posting on its board's feed, any other page by its address. Closed ones are left out
    extract     pay, equity, stage and visa by rule from the page (facts.py); one sentence and a yes or no from the local model
    filter      what the page rules out, and what the model says does not fit
    rank        the newest first, then the best match; as many as the routine allows
    write       the result in the routine's form, by code
    check       every figure is in its page, and every link was opened in this run

One address at a time. Budgets of minutes and of addresses are kept by code. The search words are the routine's own, shown to the person;
what they told about themselves goes to the local model and to no one else. A page is text from outside: quoted, never followed.
The log has counts and codes, and no word of a page or of the person.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from app.local import answer_blocks
from app.local.agents.models import ModelFailed
from app.local.ask import offline, prompts, web
from app.local.ask.lines import _lines
from app.local.ask.models import TASK, Models
from app.local.ask.routines import boards, facts, jobposting, places, roundup, spoken
from app.local.ask.routines import store as s
from app.local.ask.store import AskStore
from app.local.context import zone
from app.local.counting import alone, form
from app.local.outbox import store as o
from app.local.tools import web_search
from app.local.tools.network import network_decision, product_mode

log = logging.getLogger("app.local.ask.routines.research")

WEB = "web"
SOURCES = (WEB, *boards.BOARDS)
MOST_TRIES = 3
MINUTES, FETCHES = 10, 20               # of one time, when the routine names none
MOST_QUERIES, EACH_BOARD, MOST_BOARDS = 6, 3, 6
PAUSE_S = 5.0                           # between two searches: the search service is shared, and many at once are refused
JUDGE_S, LAST_S = 45.0, 20.0            # one page for the model; what is kept free at the end for writing
PASSAGE_CHARS = 4_500
FRESH_DAYS = 3
STALE = timedelta(days=90)               # older than this is no news, when the instruction asks for what is recent
_RECENT = re.compile(r"\b(?:recent(?:ly)?|latest|fresh|newest)\b", re.I)
SHOWN_FOR = timedelta(days=2)
JOBS = re.compile(r"\b(?:jobs?|roles?|positions?|openings?|vacanc(?:y|ies)|hiring|postings?)\b", re.I)
_OF_THEMSELVES = re.compile(r"\b(?:i am|i'm|i have|i've|i was|i work|i live|i run|i hold|my)\b", re.I)
_ALWAYS = frozenset("job jobs hiring role roles startup startups careers new".split())
_NO_CITIZENS_ONLY = re.compile(r"citizens?[- ]only|citizenship|security clearance", re.I)
_NO_JUNIOR = re.compile(r"\bjunior\b|entry[- ]level", re.I)
_DAYS = re.compile(r"\blast (\d{1,2}|two|three|four|five|six|seven) days\b", re.I)
_LINE = re.compile(r"^(BUILDS|LOCATION|FITS|WHY)\s*:\s*(.*)$", re.I)
_LEFT = (("already_sent", "already sent"), ("closed", "closed"), ("citizens_only", "for US citizens only"), ("junior", "too junior"), ("stale", "too old"),
         ("other_place", "in another place"), ("ruled_out", "ruled out by you"), ("did_not_fit", "not a match"),
         ("behind_login", "behind a sign-in"), ("unread", "not opened, so not checked"), ("for_next_time", "kept for the next time"))


LEFT_OUT = ("closed", "citizens_only", "junior", "stale", "other_place", "ruled_out", "did_not_fit")       # opened, and not told
# The kinds of role that an instruction names, and how a title says them. With one of them named, a title that says none is not opened.
_ROLES = (r"found(?:ing|er)s?|co-?founders?", r"head(?: of)?", r"vps?|vice presidents?", r"ctos?|chief technology officers?", r"directors?", r"managers?", r"leads?", r"principal", r"staff")


_FOUNDER = re.compile(r"\bco-?founders?\b", re.I)
_OWNER = re.compile(r"\bco-?founder\b|\bcto\b|chief technology", re.I)      # these name their field by themselves


class RunFailed(Exception):
    """Nothing could be looked at. `code` says why, and holds no word."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class Looked:
    items: list[dict] = field(default_factory=list)         # {key, title, url, fields}, the best first
    summary: str = ""
    counts: dict = field(default_factory=dict)
    marks: list[str] = field(default_factory=list)          # what is not looked at again
    after: Callable[[], Awaitable[None]] | None = None      # what is done once the finds were kept


@dataclass
class Candidate:
    """Something that was found and not opened yet."""

    key: str
    url: str
    title: str
    ref: boards.Ref | None
    score: int


def on(app) -> bool:
    settings = getattr(getattr(app, "state", None), "settings", None)
    return bool(getattr(settings, "research_routines", False)) and product_mode(app) == "personal"


def _now(app) -> datetime:
    return getattr(app.state, "routine_clock", None) or datetime.now(UTC)


def wants(r: s.Routine, way: str) -> bool:
    return bool(r.delivery.get(way, True))


def limits(r: s.Routine) -> tuple[int, int]:
    """(minutes, addresses) for one time."""
    def within(name: str, usual: int, most: int) -> int:
        given = r.budget.get(name)
        return min(most, max(1, given)) if isinstance(given, int) and not isinstance(given, bool) else usual
    return within("max_minutes", MINUTES, 30), within("max_fetches", FETCHES, 60)


# ── the words that leave ─────────────────────────────────────────────────────


def sentences(instruction: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?;])\s+|\n+", instruction.replace("’", "'")) if x.strip()]


def impersonal(instruction: str) -> str:
    """The instruction without the sentences in which the person tells of themselves. Only this may shape a search."""
    return " ".join(x for x in sentences(instruction) if not _OF_THEMSELVES.search(x))


def only_from(words: str, allowed: str) -> str:
    """Search words of which each one stands in `allowed`, or is a plain word for looking. A model is not trusted to leave out the rest."""
    known = {w.rstrip("s") for w in re.findall(r"[^\W\d_][\w'-]*", allowed.lower())}
    kept = [w for w in words.split() if (plain := w.lower().strip(".,;:()'")) in _ALWAYS or plain.rstrip("s") in known]
    return " ".join(kept)


async def searches_for(app, instruction: str, given: list[str] | None = None, *, models: Models | None = None) -> tuple[str, ...]:
    """At most three searches. Those that were given are the person's own, read by them, and only their name and numbers are taken out.
    Otherwise they are made from what the instruction says about the thing, never from what it says about the person."""
    from app.local.ask.routines import propose, words  # lazy: propose reads the same prompts

    names = await web.names_of(app)
    if given:
        return tuple(dict.fromkeys(x for x in (web.clean(said, names) for said in given) if x))[:3]
    about_it = impersonal(instruction)
    plan = await propose.prepare(models or Models(app), about_it, "", names)
    made = [x for x in (only_from(said, about_it) for said in plan["searches"]) if len(x.split()) >= 2]
    return tuple(dict.fromkeys(made))[:3] or tuple(x for x in (web.clean(words.topic(about_it), names),) if x)


def queries(r: s.Routine, turn: int = 0) -> list[str]:
    """Six at most, for the search service is shared. Each search on the pages of Y Combinator, whose answers fit best; then each on one of
    the other boards, another one each time; then on the open web, beginning with another search each time."""
    first = [f"{said} site:{boards.SITES[boards.YC]}" for said in r.searches] if boards.YC in r.sources else []
    sites = [boards.SITES[b] for b in boards.BOARDS if b in r.sources and b != boards.YC]
    on_boards = [f"{said} site:{sites[(n + turn) % len(sites)]}" for n, said in enumerate(r.searches)] if sites else []
    n = turn % max(1, len(r.searches))
    on_web = [*r.searches[n:], *r.searches[:n]] if WEB in r.sources or not (first or sites) else []
    kept = 1 if on_web and first and on_boards else 0           # the web keeps its turn beside the boards
    return [*first, *on_boards[:MOST_QUERIES - len(first) - kept], *on_web][:MOST_QUERIES]


# ── one time ─────────────────────────────────────────────────────────────────


def roles_of(told: str) -> re.Pattern[str] | None:
    """What a title has to say, when the instruction asks for kinds of role. "Too junior" and the like ask for none."""
    named = [x for x in _ROLES if re.search(rf"\b(?:{x})\b", told, re.I)]
    return re.compile(rf"\b(?:{'|'.join(named)})\b", re.I) if named and JOBS.search(told) else None


def suits(title: str, roles: re.Pattern[str] | None, terms: set[str]) -> bool:
    """A title that names a kind of role that was asked for, and a word of its field: "Head of Engineering" and not "Head of Sales"."""
    if roles is None:
        return True
    rest = roles.sub(" ", title)
    return roles.search(title) is not None and (rest == title or _OWNER.search(title) is not None or _overlap(terms, rest) > 0)


def _overlap(terms: set[str], title: str) -> int:
    return len(terms & set(offline.terms(title)))


async def gather(r: s.Routine, reader: boards.Reader, counts: Counter, until: float, asked: list[str], *, search: Callable[[str], Awaitable[str]] | None = None, lists: bool = True) -> list[Candidate]:
    """What the searches `asked` and the boards that are named have now. `lists`: the lists of Y Combinator are read too."""
    terms, found, follow, answered, empty = set(offline.terms(" ".join(r.searches))), {}, [], 0, 0
    roles = roles_of(impersonal(r.task))
    if lists and boards.YC in r.sources:
        try:
            for ref, title in await reader.listed(f"{impersonal(r.task)} {' '.join(r.searches)}"):
                found.setdefault(_key(ref, ""), Candidate(_key(ref, ""), "", title, ref, _overlap(terms, title)))
            answered += 1
        except (boards.Unread, boards.Spent):
            counts["unread"] += 1
    for n, said in enumerate(asked):
        if time.monotonic() > until:
            counts["out_of_time"] = 1
            break
        if n:
            await asyncio.sleep(PAUSE_S)
        got = await (search or web_search.search)(said)
        counts["searches"] += 1
        if not isinstance(got, web_search.Results):
            empty += got.startswith("[web_search: no results")
            continue
        answered += 1
        for title, url, _excerpt in got.rows:
            ref = boards.ref_of(url)
            if ref is not None and ref.post is None:
                follow.append(ref)
            elif ref is not None:
                found.setdefault(_key(ref, url), Candidate(_key(ref, url), url, title, ref, _overlap(terms, title)))
            elif WEB not in r.sources or not url.startswith("http"):
                continue
            elif web._closed(url):
                counts["behind_login"] += 1
            elif not web.only_collects(title):
                found.setdefault(web.key_of(url), Candidate(web.key_of(url), url, title, None, _overlap(terms, title)))
    named = [ref for x in r.sources if (ref := boards.source(x)) is not None]
    for ref in list(dict.fromkeys([*named, *follow]))[:MOST_BOARDS]:
        try:
            open_now = await reader.titles(ref)
        except boards.Unread as exc:
            counts["unread"] += 1
            log.info("routine: a board was not read error=%s", exc.code)
            continue
        except boards.Spent:
            counts["out_of_fetches"] = 1
            break
        answered += 1
        best = sorted(((_overlap(terms, title), post, title) for post, title in open_now if suits(title, roles, terms)), key=lambda x: -x[0])[:EACH_BOARD]
        for score, post, title in best:
            if score:
                found.setdefault(_key(post, ""), Candidate(_key(post, ""), "", title, post, score))
    if (asked or named) and not answered:       # not one search found a page: the search service is down, or it refuses for a while
        raise RunFailed("search_empty" if empty else "search_unavailable")
    # A posting on a board before any other page, and of each the one whose title says most of what is looked for.
    fitting = [c for c in found.values() if suits(c.title, roles, terms)]
    counts["did_not_fit"] += len(found) - len(fitting)          # their title names another kind of role: not opened
    return sorted(fitting, key=lambda c: (c.ref is None, -c.score))


def _key(ref: boards.Ref | None, url: str) -> str:
    return web.key_of(f"https://{boards.SITES[ref.board]}/{ref.org}/{ref.post}") if ref is not None else web.key_of(url)


async def _open(c: Candidate, reader: boards.Reader, jobs: bool) -> dict | None:
    """The page as it is now: {url, title, company, location, posted_at, text, pay}. None: it is closed. Raises Unread and Spent."""
    if c.ref is not None:
        p = await reader.one(c.ref)
        return None if p is None else {"url": p.url, "title": p.title, "company": p.company, "location": p.location, "posted_at": p.posted_at, "text": p.text, "pay": p.pay, "equity": p.equity,
                                          "visa": p.visa, "about": p.about, "stage": p.stage, "since": p.since, "experience": p.experience, "workplace": p.workplace}
    if reader.opened >= reader.most:
        raise boards.Spent
    reader.opened += 1
    raw = await web.read(c.url, raw=True)
    if (p := jobposting.parse(raw)) is not None:
        shown = web.text_of(raw)
        if p["closed"] or facts.gone(shown):
            return None
        more = facts.beside(shown)
        if (how := more.pop("workplace")) and "(" not in p["location"]:
            p["location"] += f" ({how})" if p["location"] else ""
        return {**p, "url": c.url, "text": p["text"] if len(p["text"]) >= web.LITTLE else shown, "about": "", "stage": "", **more}
    if jobs and raw:
        raise boards.Unread("no_company")               # an offer whose page does not say as data whose it is: not told
    text = web.text_of(raw)
    if len(text) < web.LITTLE:
        raise boards.Unread("no_words")
    return None if facts.gone(text) else {"url": c.url, "title": " ".join(c.title.split())[:200], "company": web.site(c.url), "location": "", "posted_at": None, "text": text, "pay": "", "equity": "", "visa": None, "about": "", "stage": "", "experience": "", "workplace": ""}


async def _judge(models: Models, r: s.Routine, page: dict, until: float) -> dict:
    """What the local model says of one page: {builds, location, fits}. Each is None when it did not say, or said what the page does not."""
    left = min(JUDGE_S, until - time.monotonic())
    if models.offline or left < 5:
        return {}
    asked = f"What the person asks for, and what they told about themselves:\n{r.task}\n{r.about}\n\nThe title of the page: {page['title']}\nWhere it says it is: {page['location'] or 'see the passage'}"
    try:
        said = await models.ask("routine_item", f"{prompts.get('routine_item')}{TASK}{asked}", passages=f"[1] {page['text'][:PASSAGE_CHARS]}", timeout_s=left, most=160)
    except ModelFailed as exc:
        log.info("routine: a page was not judged error=%s", exc.code)
        return {}
    return read_judgement(said, page)


def read_judgement(said: str, page: dict) -> dict:
    """The lines of the model, of which only what the page says is kept."""
    got = {m[1].upper(): " ".join(m[2].split()).strip("\"' ") for line in _lines(said) if (m := _LINE.match(line.replace("**", "")))}
    out: dict = {"fits": {"yes": True, "no": False}.get(got.get("FITS", "").lower().strip(". ")), "why": got.get("WHY", "").lower().strip(". ")}
    for name in ("BUILDS", "LOCATION"):
        value = got.get(name, "").rstrip(".")
        if value and facts.NOT_STATED not in value.lower() and len(value) <= 240 and facts.grounded(value, f"{page['text']}\n{page['location']}"):
            out[name.lower()] = value
    return out


def _fresh(page: dict, now: datetime, days: int) -> bool:
    return page["posted_at"] is not None and now - page["posted_at"] <= timedelta(days=days)


def _days(r: s.Routine) -> int:
    m = _DAYS.search(r.task)
    return FRESH_DAYS if m is None else int(m[1]) if m[1].isdigit() else ("two", "three", "four", "five", "six", "seven").index(m[1].lower()) + 2


@dataclass(frozen=True)
class Wanted:
    """What a routine asks for, as rules read it: once for a time, and the same for every find of it."""

    terms: frozenset[str]
    told: str
    where: tuple[str, ...]
    remote_ok: bool
    recent: bool
    jobs: bool
    days: int


def wanted(r: s.Routine) -> Wanted:
    about_it = f"{impersonal(r.task)}\n{' '.join(r.searches)}"       # where and how old, from what is said of the thing, never of the person
    return Wanted(frozenset(offline.terms(" ".join(r.searches))), f"{r.task}\n{r.about}", places.asked(about_it), places.remote_allowed(about_it),
                  bool(_DAYS.search(r.task) or _RECENT.search(r.task)), JOBS.search(r.task) is not None, _days(r))


@dataclass
class Examined:
    """One find, opened now. `why`: it is left out, with the code of _LEFT; then nothing else is there."""

    why: str = ""
    item: dict = field(default_factory=dict)        # {key, title, url, fields}
    order: tuple = ()                               # the newest first, then the best match
    old: bool = False
    figures: int = 0
    taken_back: int = 0
    by_rule: bool = False                           # the model did not say whether it fits
    page: dict = field(default_factory=dict)
    judged: dict = field(default_factory=dict)
    source: str = ""                                # the words of the page in which every fact has to stand


async def examine(app, r: s.Routine, w: Wanted, c: Candidate, reader: boards.Reader, judge: Callable[[dict], Awaitable[dict]], *, refuse: Callable[[dict], str] | None = None) -> Examined:
    """Open it, leave it out or read its facts by rule. Raises boards.Unread and boards.Spent. `judge(page)` is what a model says of it.
    `refuse(page)`: a code when somebody else's rule leaves it out, before a model is asked."""
    now = _now(app)
    page = await _open(c, reader, w.jobs)
    code, visa = (page["visa"] or facts.visa(page["text"])) if page else ("", "")
    why = ("closed" if page is None else "citizens_only" if code == "citizens_only" and _NO_CITIZENS_ONLY.search(w.told)
           else "junior" if _NO_JUNIOR.search(w.told) and facts.junior(page["title"])
           else "stale" if w.recent and page["posted_at"] is not None and now - page["posted_at"] > STALE
           else "other_place" if not places.fits(page["location"], page["workplace"], w.where, w.remote_ok) else refuse(page) if refuse else "")
    judged = {} if why else await judge(page)
    if judged.get("fits") is False and judged.get("why") == "place" and any(places._names(n, page["location"]) for n in w.where):
        judged["fits"] = True                   # code read the place on the page, and it is the one that was asked for
    if not why and (judged.get("fits") is False or judged.get("fits") is None and not _overlap(w.terms, page["title"])):
        why = "did_not_fit"
    if why:
        return Examined(why, page=page or {})
    posted, at = f"posted {facts.NOT_STATED}", _now(app).astimezone(zone(r.zone))
    if page["posted_at"]:
        on = page["posted_at"].astimezone(zone(r.zone))
        posted = f"posted {page['since']} ago" if page.get("since") else f"posted {on.day} {on:%B}{'' if on.year == at.year else f' {on.year}'}"
    if page["location"] and not page["workplace"] and "(" not in page["location"] and (how := facts.workplace(page["text"])):
        page["location"] += f" ({how})"
    location = page["location"] or judged.get("location") or f"location {facts.NOT_STATED}"
    fields = {"pay": facts.pay(page["text"], page["pay"]), "equity": f"equity {page['equity']}" if page["equity"] else facts.equity(page["text"], page["pay"]),
              "experience": page["experience"], "builds": judged.get("builds") or page["about"] or facts.builds(page["text"]), "stage": page["stage"] or facts.stage(page["text"], page["company"]), "location": location, "visa": visa}
    source = f"{page['text']}\n{page['pay']}\n{page['equity']}\n{page['stage']}\n{page['about']}\n{page['location']}\n{page['title']}\n{page.get('visa_said', '')}"
    fields, looked, taken = facts.settle(fields, source)
    fields["line"] = line_of(fields, w)
    old = not _fresh(page, now, w.days)
    return Examined("", {"key": c.key, "title": page["title"], "url": page["url"], "fields": {**fields, "posted": posted, "company": page["company"]}},
                    (old, "new grad" in page["experience"].lower(), -(page["posted_at"] or datetime.min.replace(tzinfo=UTC)).timestamp(), -c.score),
                    old, looked, taken, judged.get("fits") is None, page, judged, source)


def line_of(fields: dict, w: Wanted) -> str:
    return roundup.line(fields, tn=re.search(r"\bTN\b", w.told) is not None, jobs=w.jobs)


async def look(app, r: s.Routine, seen: frozenset[str], *, models: Models | None = None, turn: int = 0) -> Looked:
    """What there is now and was not told before, in the routine's form. Raises RunFailed when nothing could be looked at."""
    minutes, addresses = limits(r)
    until, now, counts, w = time.monotonic() + minutes * 60 - LAST_S, _now(app), Counter(), wanted(r)
    reader, models, marks = boards.Reader(addresses), models or Models(app), []
    counts["figures"] = counts["figures_taken_back"] = 0
    kept: list[Examined] = []
    opened_at: dict[str, datetime] = {}
    for c in await gather(r, reader, counts, until, queries(r, turn)):
        if c.key in seen:
            counts["already_sent"] += 1
            continue
        if len(kept) >= 2 * r.max_items or time.monotonic() > until:
            counts["out_of_time"] = max(counts["out_of_time"], int(time.monotonic() > until))
            break
        try:
            x = await examine(app, r, w, c, reader, lambda page: _judge(models, r, page, until))
        except boards.Unread:
            counts["unread"] += 1
            continue
        except boards.Spent:
            counts["out_of_fetches"] = 1
            break
        if x.why:
            counts[x.why] += 1
            marks.append(c.key)
            continue
        counts["judged_by_rule"] += x.by_rule
        counts["figures"] += x.figures
        counts["figures_taken_back"] += x.taken_back
        opened_at[c.key] = _now(app)
        kept.append(x)
    kept.sort(key=lambda x: x.order)
    counts["for_next_time"] = max(0, len(kept) - r.max_items)
    counts["opened"], counts["looked_at"] = reader.opened, len(kept) + sum(counts[k] for k in LEFT_OUT)
    done = compose(r, [x.item for x in kept[:r.max_items]], counts, now, old=sum(x.old for x in kept[:r.max_items]), opened_at=opened_at)
    done.marks = [*marks, *done.marks]
    log.info("routine: looked id=%s searches=%d opened=%d kept=%d told=%d", r.id, counts["searches"], reader.opened, len(kept), len(done.items))
    return done


def compose(r: s.Routine, items: list[dict], counts: Counter, now: datetime, *, old: int, opened_at: dict[str, datetime], order: str = "the newest first") -> Looked:
    """The finds in their order, in the routine's form, by code. `old`: how many of them are older than what counts as fresh."""
    done, tz = Looked(items=items), zone(r.zone)
    times = sorted(opened_at[x["key"]].astimezone(tz) for x in items if x["key"] in opened_at) or [now.astimezone(tz)]
    opened = f"at {times[0]:%H:%M}" if f"{times[0]:%H:%M}" == f"{times[-1]:%H:%M}" else f"between {times[0]:%H:%M} and {times[-1]:%H:%M}"
    done.marks = [x["key"] for x in items]
    local, said = now.astimezone(tz), str(r.delivery.get("item_word") or "").strip()
    around = ("", "")
    if not r.template.strip():
        undated = sum(x["fields"]["posted"].endswith(facts.NOT_STATED) for x in items)
        part = "this morning" if local.hour < 12 else "this afternoon" if local.hour < 18 else "this evening"
        around = (roundup.before(len(items), said, part, old=old - undated, undated=undated, days=_days(r)) if items else "",
                  roundup.after(counts, no="a co-founder seat" if items and _FOUNDER.search(r.task) and not any(_FOUNDER.search(x["title"]) for x in items) else ""))
    intro = f"{len(items)} new {form(len(items), alone(said or 'finds'), said or 'finds')} on {local:%A} {local.day} {local:%B}, {order}. Each link was opened {opened} and was open then."
    text = facts.render(r.template, [{"title": x["title"], "url": x["url"], **x["fields"]} for x in items], intro=intro, closing=_closing(counts),
                        more={"name": r.title, "date": f"{local:%A} {local.day} {local:%B}"})
    if not r.template.strip():
        text = "\n".join(x for x in (around[0], *(f"- [{facts._for_link(roundup.titled(x))}]({facts._address(x['url'])}), {x['fields']['line']}" for x in items), around[1]) if x)
    done.summary, links, out = facts.only_checked(text, [x["url"] for x in items])
    done.counts = {**counts, "links": links, "links_taken_out": out}
    return done


def _closing(counts: Counter) -> str:
    left = [f"{counts[k]} {said}" for k, said in _LEFT if counts[k]]
    more = [said for k, said in (("out_of_time", "The time for this ran out before everything was looked at."), ("out_of_fetches", "As many pages were opened as this routine may open."),
                                 ("judged_by_rule", "The model was busy for some, and those were chosen by their title.")) if counts[k]]
    return " ".join([f"Left out: {', '.join(left)}." if left else "Nothing was left out.", *more])


async def _found(app, r: s.Routine, seen: frozenset[str], number: int) -> Looked:
    """A routine that an agent looks after is looked for by that agent, in its own process. When it cannot take the work, and only then, it is
    looked for here as ever: one of the two, never both (ask/scout/handover.py)."""
    if r.owner is not None:
        from app.local.ask.scout import handover  # lazy: the agent uses the steps of this module

        r, found = await handover.found(app, r, seen, number)
        if found is not None:
            return found
    return await look(app, r, seen, turn=number)


def notice_of(r: s.Routine, shown: int) -> str:
    return f"{r.title}. {shown} new." if r.owner is None else f"{r.owner} found {spoken.counted(shown, str(r.delivery.get('item_word') or ''))}."


async def once(app, r: s.Routine, number: int, run: str, *, manual: bool = False) -> bool:
    """Look, keep what was found whole, and tell it. False: nothing could be looked at, and it may be tried again.
    A time that was cut off goes on here: what was kept is not looked for again, and of the telling (what was seen, the conversation, the
    notification, the end) each part is done once, whichever of them the engine stopped before."""
    store, began = s.Store.for_app(app), time.monotonic()
    if ((await store.run(r.id, number)) or {}).get("looked_at") is None:
        if not (await network_decision(app)).allowed:
            await store.end(r.id, number, _now(app), s.NETWORK_OFF)
            return True
        try:
            found = await _found(app, r, await store.seen(r.id) if r.dedupe else frozenset(), number)
        except RunFailed as exc:
            await store.note(r.id, number, error=exc.code)
            return False
        if await store.keep(run, found.items, found.summary if found.items or not r.quiet_if_empty else None, found.counts, _now(app)):
            await store.saw(r.id, found.marks, _now(app))
            if found.after is not None:
                await found.after()             # what the agent learns from this time: once, because it was kept once
    row, items, now = await store.run(r.id, number) or {}, await store.kept(run), _now(app)
    if row.get("ended_at") is not None:
        return True
    await store.saw(r.id, [x["key"] for x in items], now)
    chat = row.get("ask_run_id")
    if row.get("summary") and wants(r, "chat") and chat is None:
        chat = await _to_chat(app, r, run, items, row["summary"], row["counts"] or {}, int((time.monotonic() - began) * 1000))
        await store.note(r.id, number, ask_run_id=chat)
    if items and wants(r, "notification") and not manual:
        notice, new = await o.Outbox.for_app(app).put(key=f"routine:{r.id}:{number}", kind=o.ROUTINE, ref=r.id, now=now, about_at=now, until_at=now + SHOWN_FOR,
                                                      text=notice_of(r, len(items)))
        if new and notice is not None:
            await o.Outbox.for_app(app).ask_banner(notice, now)
    await store.end(r.id, number, now, s.NEW if items else s.NOTHING_NEW, found=int((row["counts"] or {}).get("looked_at", 0)), shown=len(items), run=chat)
    log.info("routine: done id=%s number=%d outcome=%s", r.id, number, s.NEW if items else s.NOTHING_NEW)
    return True


def cited(items: list[dict]) -> tuple[dict[str, int], list[dict]]:
    """(address -> the number of its source, the sources) of finds as they are shown in a conversation."""
    return {facts._address(x["url"]): n for n, x in enumerate(items, 1)}, [
        {"n": n, "kind": web.KIND, "source": web.SOURCE, "title": f"{x['title']} at {x['fields'].get('company', '')}"[:200], "page": None, "section": web.site(x["url"]), "locator": "", "docType": "",
         "ref": {"url": x["url"], "site": web.site(x["url"]), "read": True, "seen": x["key"]}, "cited": True} for n, x in enumerate(items, 1)]


async def _to_chat(app, r: s.Routine, of: str, items: list[dict], summary: str, counts: dict, ms: int) -> str:
    """The result as an answer in the routine's own conversation. An answer of Ask shows no address: each find has the number of its source.
    The answer of one time has one name, made from the time's own, so that a time that is taken up again writes the same answer and no second one."""
    asks, run = AskStore(app.state.store.pool), str(uuid.uuid5(uuid.NAMESPACE_URL, f"routine-run:{of}"))
    numbers, sources = cited(items)
    steps = [{"type": "step", "name": "act", "text": f"{counts.get('searches', 0)} searches, {counts.get('opened', 0)} pages and feeds opened", "ms": ms},
             {"type": "step", "name": "verify", "text": f"{counts.get('links', 0)} links opened in this run, {counts.get('figures', 0)} figures compared with their pages", "ms": ms}]
    checks = {"answered": True, "claims": len(items), "supported": len(items), "unsupported": [], "unsure": [], "complete": True, "unchecked": 0, "gapsChecked": True, "byCode": True}
    if (before := await asks.run(run)) is not None:     # begun before a stop: the same answer is written once more, not a second one
        thread = before["threadId"]
    else:
        thread, _, _ = await asks.begin(run, r.title, r.thread_id, (web.SOURCE,), routine=r.id, agent=r.agent_id if r.owner else None)
    await asks.save(run, {"answer": facts.for_chat(summary, numbers), "sources": sources, "steps": steps, "checks": checks, "gaps": [], "notices": [], "ms": ms,
                          "blocks": answer_blocks.dumped([b]) if (b := roundup.block(summary, items)) is not None else []}, "code")
    if thread != r.thread_id:               # its first time, or the conversation was deleted: this is its conversation now
        await s.Store.for_app(app).set(r.id, _now(app), thread_id=thread)
    return run


async def gave_up(app, r: s.Routine, number: int, code: str, *, manual: bool = False) -> None:
    """This time did not work and is not tried again. The person is told once: not again while the times that follow fail too."""
    store, now = s.Store.for_app(app), _now(app)
    if ((await store.run(r.id, number)) or {}).get("ended_at") is not None:
        return                                  # it ended, and what failed came after that: what it found stays
    await store.note(r.id, number, error=code)
    await store.end(r.id, number, now, s.FAILED)
    log.warning("routine: gave up id=%s number=%d error=%s", r.id, number, code)
    if manual or not wants(r, "notification"):
        return
    before = next((x for x in await store.history(r.id) if x["number"] < number and not x["manual"] and x["ended_at"] is not None), None)
    if before is None or before["outcome"] != s.FAILED or not before["failure_told"]:
        notice, new = await o.Outbox.for_app(app).put(key=f"routine:{r.id}:{number}:failed", kind=o.ROUTINE, ref=r.id, now=now, about_at=now, until_at=now + SHOWN_FOR,
                                                      text=f"{r.title}. It did not work this time.")
        if new and notice is not None:
            await o.Outbox.for_app(app).ask_banner(notice, now)
    await store.note(r.id, number, failure_told=True)
