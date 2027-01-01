"""The public feeds of three job boards: Ashby, Greenhouse and Lever. Each company that uses one of them publishes its open
postings there for programs to read, without a sign-in. A posting that its feed still lists is open; one that it does not list is closed.

What leaves this machine: the name of a board (the company's, as it stands in the address of its postings) and the number of a
posting, to the board's own service. Nothing about the person. The request names the program and its version, and no one else.

What comes back is text from outside: it is read by rule (facts.py), quoted to a model as a passage, and never followed.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from app.local.ask import web
from app.local.ask.routines import yc
from app.local.egress import gate
from app.local.version import engine_version

log = logging.getLogger("app.local.ask.routines.boards")

ASHBY, GREENHOUSE, LEVER = "ashby", "greenhouse", "lever"
YC = "ycombinator"
BOARDS = (YC, ASHBY, GREENHOUSE, LEVER)
SITES = {YC: yc.SITE, ASHBY: "jobs.ashbyhq.com", GREENHOUSE: "greenhouse.io", LEVER: "jobs.lever.co"}      # where a search looks for their postings
SENT_TO = "the job boards Y Combinator, Ashby, Greenhouse and Lever"
READ_S, MOST_BYTES = 12.0, 8_000_000
TEXT_CHARS = 20_000
TRANSPORT: httpx.AsyncBaseTransport | None = None       # a test puts its own here

_NAME = r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}"
_PAGES = (
    (ASHBY, re.compile(rf"^jobs\.ashbyhq\.com/({_NAME})(?:/([0-9a-f-]{{36}}))?(?:/application)?$", re.I)),
    (GREENHOUSE, re.compile(rf"^(?:boards|job-boards)\.greenhouse\.io/({_NAME})(?:/jobs/(\d{{4,20}}))?$", re.I)),
    (LEVER, re.compile(rf"^jobs\.lever\.co/({_NAME})(?:/([0-9a-f-]{{36}}))?(?:/apply)?$", re.I)),
)
_SOURCE = re.compile(rf"^({'|'.join(BOARDS)}):({_NAME})$")


class Unread(Exception):
    """The board did not answer, or not in a form that is known. `code` says which, and holds no word of it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Spent(Exception):
    """As many addresses were opened as this time may open."""


@dataclass(frozen=True)
class Ref:
    """A posting on a board, or with no `post` the board of one company."""

    board: str
    org: str
    post: str | None = None


@dataclass(frozen=True)
class Posting:
    ref: Ref
    url: str                    # the address of the posting, as its board gives it
    title: str
    company: str
    location: str
    posted_at: datetime | None
    text: str                   # the words of the posting, without marks of layout
    pay: str = ""               # as the board states it in a field of its own; empty: it has none
    equity: str = ""            # the same of a share in the company
    visa: tuple[str, str] | None = None     # the same of visas, as facts.visa gives it
    about: str = ""             # what the company says of itself in a line
    stage: str = ""
    since: str = ""             # "about 1 month": for a board that gives no day. `posted_at` is then only as near as that
    experience: str = ""        # what it asks for, as the board states it
    workplace: str = ""         # hybrid, on site or remote, as the board states it; empty: it does not say


def ref_of(url: str) -> Ref | None:
    """The posting or the board that an address of a page stands for. None: no page of the three."""
    p = urlsplit(url.strip())
    if p.scheme not in ("http", "https") or not p.hostname:
        return None
    if (found := yc.ref_of(f"{p.hostname}{p.path.rstrip('/')}")) is not None:
        return Ref(YC, *found)
    for board, pattern in _PAGES:
        if m := pattern.match(f"{p.hostname.removeprefix('www.')}{p.path.rstrip('/')}"):
            return Ref(board, m[1], m[2])
    return None


def source(said: str) -> Ref | None:
    """ "greenhouse:name": the board of one company, as a person names it among the sources."""
    m = _SOURCE.match(said.strip())
    return Ref(m[1], m[2]) if m else None


def _when(value) -> datetime | None:
    try:
        if isinstance(value, int | float):
            return datetime.fromtimestamp(value / 1000, UTC)
        return datetime.fromisoformat(value).astimezone(UTC) if isinstance(value, str) and value else None
    except (ValueError, OverflowError, OSError):
        return None


def _plain(words) -> str:
    return "\n".join(line for x in str(words or "").splitlines() if (line := " ".join(x.split())))[:TEXT_CHARS]


def _name(org: str) -> str:
    """A company's name from the name of its board, when the board gives none: "north-wind" is "North Wind"."""
    return " ".join(w[:1].upper() + w[1:] for w in re.split(r"[-_.]+", org) if w)


_WORKPLACE = {"hybrid": "hybrid", "onsite": "on site", "remote": "remote"}


def _place(location, workplace, remote=None, more=()) -> tuple[str, str]:
    """(where it is, as it is told; how one works there: hybrid, on site, remote, or "" when the board does not say). What the board
    says of the workplace comes first; its yes or no to "remote" only counts without that."""
    places = "; ".join(dict.fromkeys(x for x in (_line(location), *(_line(m) for m in more)) if x))
    how = _WORKPLACE.get(re.sub(r"[^a-z]", "", str(workplace or "").lower()), "")
    said = how or ("remote possible" if remote is True else "")
    return (f"{places} ({said})" if places and said else places or said), how or ("remote" if remote is True and not places else "")


def _ashby(ref: Ref, j: dict) -> Posting:
    money = j.get("compensation") if isinstance(j.get("compensation"), dict) and j.get("shouldDisplayCompensationOnJobPostings", True) else {}
    tiers = _line(money.get("compensationTierSummary"))        # "140K to 180K, offers equity": it stands on the posting, so it is part of its words
    words = _plain(j.get("descriptionPlain")) + (f"\nCompensation: {tiers}" if tiers else "")
    more = [x.get("location") for x in j.get("secondaryLocations") or [] if isinstance(x, dict)]
    where, how = _place(j.get("location"), j.get("workplaceType"), j.get("isRemote"), more)
    return Posting(Ref(ASHBY, ref.org, str(j.get("id") or "")), str(j.get("jobUrl") or ""), _line(j.get("title")), _name(ref.org), where, _when(j.get("publishedAt")), words,
                   _line(money.get("scrapeableCompensationSalarySummary")) or tiers.split("•")[0].strip(), workplace=how)


def _greenhouse(ref: Ref, j: dict) -> Posting:
    return Posting(Ref(GREENHOUSE, ref.org, str(j.get("id") or "")), str(j.get("absolute_url") or ""), _line(j.get("title")), _line(j.get("company_name")) or _name(ref.org),
                   _line((j.get("location") or {}).get("name")), _when(j.get("first_published") or j.get("updated_at")), web.text_of(html.unescape(str(j.get("content") or "")))[:TEXT_CHARS])


def _lever(ref: Ref, j: dict) -> Posting:
    lists = "\n".join(f"{_line(x.get('text'))}\n{web.text_of(str(x.get('content') or ''))}" for x in j.get("lists") or [] if isinstance(x, dict))
    pay, money = "", j.get("salaryRange") if isinstance(j.get("salaryRange"), dict) else None
    if money and isinstance(money.get("min"), int | float) and isinstance(money.get("max"), int | float):
        pay = f"{money.get('currency') or ''} {money['min']:,.0f} to {money['max']:,.0f} {_line(money.get('interval')).replace('-', ' ')}".strip()
    words = "\n".join(_plain(x) for x in (j.get("descriptionPlain"), lists, j.get("additionalPlain"), j.get("salaryDescriptionPlain")) if x)
    categories = j.get("categories") if isinstance(j.get("categories"), dict) else {}
    where, how = _place(categories.get("location"), j.get("workplaceType"), None, categories.get("allLocations") if isinstance(categories.get("allLocations"), list) else ())
    return Posting(Ref(LEVER, ref.org, str(j.get("id") or "")), str(j.get("hostedUrl") or ""), _line(j.get("text")), _name(ref.org),
                   where, _when(j.get("createdAt")), words[:TEXT_CHARS], pay, workplace=how)


def _line(words) -> str:
    return " ".join(str(words or "").split())[:200]


class Reader:
    """The boards for one time of a routine: one address after the other, each board's list once, and no more addresses than `most`."""

    def __init__(self, most: int) -> None:
        self.most, self.opened = most, 0
        self._lists: dict[tuple[str, str], list[dict]] = {}

    async def _get(self, url: str, *, words: bool = False) -> object | None:
        """What the board answered, None for "there is no such thing". Raises Unread and Spent."""
        if self.opened >= self.most:
            raise Spent
        self.opened += 1
        try:
            async with asyncio.timeout(READ_S):
                async with gate.client(gate.BOARD, timeout=READ_S, transport=TRANSPORT, follow_redirects=False, trust_env=False,
                                             headers={"User-Agent": f"VoxScribe/{engine_version()}", "Accept": "text/html" if words else "application/json"}) as client:
                    async with client.stream("GET", url) as reply:
                        if reply.status_code == 404:
                            return None
                        if reply.status_code != 200:
                            raise Unread(f"status_{reply.status_code}")
                        got = bytearray()
                        async for piece in reply.aiter_bytes():
                            got += piece
                            if len(got) > MOST_BYTES:
                                raise Unread("too_long")
            return bytes(got).decode("utf-8", "replace") if words else json.loads(bytes(got))
        except (TimeoutError, httpx.HTTPError, httpx.InvalidURL) as exc:
            log.info("boards: not read error=%s", type(exc).__name__)
            raise Unread(type(exc).__name__) from None
        except ValueError:
            raise Unread("not_json") from None

    async def _list(self, ref: Ref) -> list[dict]:
        """Every posting of one company, as its board gives them. Ashby and Lever give the words too; Greenhouse gives them for one posting at a time."""
        key = (ref.board, ref.org)
        if key not in self._lists:
            url = {ASHBY: f"https://api.ashbyhq.com/posting-api/job-board/{ref.org}?includeCompensation=true",
                   GREENHOUSE: f"https://boards-api.greenhouse.io/v1/boards/{ref.org}/jobs",
                   LEVER: f"https://api.lever.co/v0/postings/{ref.org}?mode=json"}[ref.board]
            got = await self._get(url)
            rows = got.get("jobs") if isinstance(got, dict) else got
            self._lists[key] = [j for j in rows if isinstance(j, dict) and j.get("isListed", True)] if isinstance(rows, list) else []
        return self._lists[key]

    async def one(self, ref: Ref) -> Posting | None:
        """The posting as it stands on its board now. None: the board does not list it any more. Raises Unread and Spent."""
        if ref.board == YC:
            url = yc.address(ref.org, ref.post)
            page = await self._get(url, words=True)
            if (p := yc.parse(page) if isinstance(page, str) else None) is None:
                return None
            where, how = _place(p["location"].split(" / ")[0], "remote" if re.fullmatch(r"remote\b.*", p["location"], re.I) else "", None, p["location"].split(" / ")[1:])
            return Posting(ref, url, p["title"], p["company"], where, p["posted_at"], p["text"], p["pay"], p["equity"], p["visa"], p["one_liner"], f"YC {p['batch']}" if p["batch"] else "", p["since"], p["experience"], how)
        if ref.board == ASHBY:          # it has no address for one posting
            found = next((j for j in await self._list(ref) if str(j.get("id")) == ref.post), None)
        else:
            url = f"https://boards-api.greenhouse.io/v1/boards/{ref.org}/jobs/{ref.post}" if ref.board == GREENHOUSE else f"https://api.lever.co/v0/postings/{ref.org}/{ref.post}"
            found = await self._get(url)
        if not isinstance(found, dict):
            return None
        made = {ASHBY: _ashby, GREENHOUSE: _greenhouse, LEVER: _lever}[ref.board](ref, found)
        return made if made.url.startswith("https://") and made.title else None

    async def listed(self, words: str) -> list[tuple[Ref, str]]:
        """(posting, its title) from the lists of Y Combinator that fit the words."""
        out = []
        for url in yc.lists(words):
            page = await self._get(url, words=True)
            out += [(Ref(YC, company, post), title) for company, post, title in yc.parse_list(page)] if isinstance(page, str) else []
        return list(dict.fromkeys(out))

    async def titles(self, ref: Ref) -> list[tuple[Ref, str]]:
        """(posting, its title) for all that a company has open, to choose from before any is opened."""
        name = "text" if ref.board == LEVER else "title"
        return [(Ref(ref.board, ref.org, str(j["id"])), _line(j.get(name))) for j in await self._list(ref) if j.get("id") and j.get(name)]
