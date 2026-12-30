"""The facts that a job page of any site carries as data: schema.org's JobPosting, which sites write for search engines. The title, the
company, the day, the pay and the place are fields there, so that a title is not taken from the heading of a window, and the company is
not the name of the site (VOX-GOL-005).

    parse(page) -> {title, company, location, workplace, posted_at, closed, pay, text} | None

A page without it, or without a company in it, gives None: whose offer it is cannot be said then. By rule; text from outside is quoted, never followed.
"""
from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime

_DATA = re.compile(r"<script[^>]*application/ld(?:\+|&#x2B;|&#43;)json[^>]*>(.*?)</script>", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_BREAK = re.compile(r"<(?:br|/p|/li|/h\d|/div)[^>]*>", re.I)
_PER = {"YEAR": "per year", "MONTH": "per month", "WEEK": "per week", "DAY": "per day", "HOUR": "per hour"}


def _line(words: object, most: int = 200) -> str:
    return " ".join(html.unescape(html.unescape(str(words or ""))).split())[:most]


def _all(x: object) -> Iterator[dict]:
    if isinstance(x, list):
        for y in x:
            yield from _all(y)
    elif isinstance(x, dict):
        yield x
        yield from _all(x.get("@graph"))


def _when(said: object) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(said or "").strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _places(said: object) -> str:
    out = []
    for x in _all(said):
        a = x.get("address")
        if isinstance(a, dict):
            out.append(", ".join(dict.fromkeys(_line(a[k], 60) for k in ("addressLocality", "addressRegion") if a.get(k))))
        elif isinstance(a, str):
            out.append(_line(a, 80))
    return "; ".join(dict.fromkeys(x for x in out if x))[:200]


def _pay(said: object) -> str:
    money = next(_all(said), {})
    value = money.get("value") if isinstance(money.get("value"), dict) else money
    try:
        low, high = (float(value.get(k) or value.get("value") or 0) for k in ("minValue", "maxValue"))
    except (TypeError, ValueError):
        return ""
    if low <= 0 or high < low:
        return ""
    span = f"{low:,.0f}" if low == high else f"{low:,.0f} to {high:,.0f}"
    return " ".join(x for x in (_line(money.get("currency"), 3), span, _PER.get(str(value.get("unitText") or "").upper(), "")) if x)


def parse(page: str, now: datetime | None = None) -> dict | None:
    for m in _DATA.finditer(page):
        try:
            found = json.loads(m[1].strip(), strict=False)
        except ValueError:
            continue
        for j in _all(found):
            if "JobPosting" not in (j.get("@type") if isinstance(j.get("@type"), list) else [j.get("@type")]):
                continue
            who = j.get("hiringOrganization")
            company = _line(who.get("name") if isinstance(who, dict) else who, 80)
            if not company or not j.get("title"):
                continue
            words = _TAG.sub(" ", _BREAK.sub("\n", html.unescape(str(j.get("description") or ""))))
            until, how = _when(j.get("validThrough")), str(j.get("jobLocationType") or "").upper()
            return {"title": _line(j["title"]), "company": company, "location": _places(j.get("jobLocation")), "workplace": "remote" if how == "TELECOMMUTE" else "", "posted_at": _when(j.get("datePosted")),
                    "closed": until is not None and until < (now or datetime.now(UTC)), "pay": _pay(j.get("baseSalary")),
                    "text": "\n".join(x for y in words.splitlines() if (x := _line(y, 4000)))[:20_000]}
    return None
