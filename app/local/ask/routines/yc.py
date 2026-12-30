"""The public job pages of Y Combinator (ycombinator.com/companies/<name>/jobs/<number>-<title>), read as programs may: its robots.txt allows
them, no sign-in is needed, and each page carries its facts as data. Pay, equity, what the company says about visas, the experience it asks
for and its batch are fields there, so nothing has to be found in the words.

    ref_of(url)         the posting that an address stands for
    lists(words)        the addresses of the lists to look through for these words
    parse_list(text)    [(company, posting, title)] of such a list
    parse(text, ref)    the posting as it stands now; None when the page has none

No network here: boards.py asks, within its budget. What comes back is text from outside: read by rule, quoted, never followed.
"""
from __future__ import annotations

import html
import json
import re
from datetime import UTC, datetime, timedelta

HOST = "https://www.ycombinator.com"
SITE = "ycombinator.com/companies"
_PAGE = re.compile(r"^(?:www\.)?ycombinator\.com/companies/([a-z0-9][a-z0-9-]{0,79})/jobs/([A-Za-z0-9]{5,12}(?:-[a-z0-9-]{0,120})?)$", re.I)
_DATA = re.compile(r'data-page="([^"]+)"')
_AGO = re.compile(r"(?:about |over |almost )?(\d+|an?)\s*(minute|hour|day|month|year)s?", re.I)
_DAYS = {"minute": 0, "hour": 0, "day": 1, "month": 30, "year": 365}
_ROLES = (("software-engineer", re.compile(r"\b(?:engineer|engineering|developer|technical|cto)\b", re.I)),
          ("science", re.compile(r"\b(?:scientist|research)\b", re.I)), ("product", re.compile(r"\bproduct\b", re.I)), ("designer", re.compile(r"\bdesign", re.I)), ("sales", re.compile(r"\bsales\b", re.I)),
          ("marketing", re.compile(r"\bmarketing\b", re.I)))
_PLACES = (("san-francisco", re.compile(r"\b(?:sf|san francisco|bay area)\b", re.I)), ("new-york", re.compile(r"\bnew york|nyc\b", re.I)), ("los-angeles", re.compile(r"\blos angeles\b", re.I)),
           ("remote", re.compile(r"\bremote\b", re.I)))
# What the field says of visas -> (the code of facts.visa, the words)
_VISA = {"will sponsor": ("sponsorship", "visa sponsorship offered"), "us citizen/visa only": ("authorization", "US work authorization asked, sponsorship not stated"),
         "us citizenship/visa not required": ("open", "no US work authorization needed")}


def ref_of(host_and_path: str) -> tuple[str, str] | None:
    """(the company, the posting) of "www.ycombinator.com/companies/name/jobs/AbC123-title"."""
    m = _PAGE.match(host_and_path)
    return (m[1].lower(), m[2]) if m else None


def address(company: str, posting: str) -> str:
    return f"{HOST}/companies/{company}/jobs/{posting}"


def lists(words: str) -> list[str]:
    """At most two lists. That of the place comes first, for it holds the most and the rarest titles; those of a role are one list for all of engineering."""
    place = next((slug for slug, rule in _PLACES if rule.search(words)), None)
    at = [f"{HOST}/jobs/location/{place}"] if place and place != "remote" else []
    return [*at, *(f"{HOST}/jobs/role/{role}" + (f"/{place}" if place else "") for role, rule in _ROLES if rule.search(words))][:2]


def _props(text: str) -> dict:
    m = _DATA.search(text)
    try:
        found = json.loads(html.unescape(m[1])).get("props") if m else None
    except ValueError:
        found = None
    return found if isinstance(found, dict) else {}


def parse_list(text: str) -> list[tuple[str, str, str]]:
    out = []
    for j in _props(text).get("jobPostings") or []:
        if isinstance(j, dict) and (ref := ref_of(f"ycombinator.com{j.get('url') or ''}")) is not None and j.get("title"):
            out.append((*ref, " ".join(str(j["title"]).split())[:200]))
    return out


def _since(said: object, now: datetime) -> datetime | None:
    """"5 days", "about 2 months": the page has no day, so this is as near as it says."""
    m = _AGO.search(str(said or ""))
    return now - timedelta(days=(1 if m[1].lower().startswith("a") else int(m[1])) * _DAYS[m[2].lower()]) if m else None


def _plain(words: object) -> str:
    text = re.sub(r"\\\n|\\n|\r", "\n", str(words or ""))
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return "\n".join(line for x in re.sub(r"[*_#`\\]+", " ", text).splitlines() if (line := " ".join(x.split())))


def parse(text: str, now: datetime | None = None) -> dict | None:
    """{title, company, location, posted_at, about, text, pay, equity, visa, experience, batch, team, one_liner}. None: no posting stands there."""
    props = _props(text)
    j, c = props.get("job"), props.get("company") if isinstance(props.get("company"), dict) else {}
    if not isinstance(j, dict) or not j.get("title"):
        return None
    company, one_liner = " ".join(str(j.get("companyName") or c.get("name") or "").split()), " ".join(str(j.get("companyOneLiner") or c.get("one_liner") or "").split())
    batch, team = str(j.get("companyBatchName") or c.get("batch_name") or "").strip(), str(c.get("team_size") or "").strip()
    pay, equity = " ".join(str(j.get("salaryRange") or "").split()), " ".join(str(j.get("equityRange") or "").split())
    said = str(j.get("visa") or "").strip()
    lines = [f"{company} (YC {batch})" if batch else company, one_liner, _plain(j.get("description")), f"Pay: {pay}" if pay else "", f"Equity: {equity}" if equity else "",
             f"Experience: {j.get('minExperience')}" if j.get("minExperience") else "", f"Visa: {said}" if said else "", f"Team size: {team}" if team else ""]
    return {"title": " ".join(str(j["title"]).split())[:200], "company": company, "location": " ".join(str(j.get("location") or "").split())[:200], "posted_at": _since(j.get("createdAt"), now or datetime.now(UTC)), "since": " ".join(str(j.get("createdAt") or "").split())[:40] if _AGO.search(str(j.get("createdAt") or "")) else "",
            "text": "\n".join(x for x in lines if x)[:20_000], "pay": pay, "equity": equity, "visa": _VISA.get(said.lower()), "experience": str(j.get("minExperience") or ""), "batch": batch, "team": team,
            "one_liner": one_liner}
