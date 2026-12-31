"""How good a find is for the person. The local model reads the page once and gives points and a reason; every other point is a rule over what
was read. The weights are the person's (profile.py), so that a preference changes the order and nothing else.

    judge(...)      what the model says of a page: what the old way asks (research._judge), and SCORE and REASON
    features(...)   each thing that counts, from 0 to 1
    points(...)     0 to 100: the features by their weights
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime

from app.local.agents.models import ModelFailed
from app.local.ask import offline, prompts
from app.local.ask.lines import _lines
from app.local.ask.models import TASK
from app.local.ask.routines import facts, research
from app.local.ask.routines import store as s

# How much each counts when nothing was learned. The person's weights are factors on these, from 0.5 to 2.
USUAL = {"fit": 3.0, "seniority": 1.5, "field": 1.0, "visa": 1.0, "fresh": 2.0, "pay": 0.5, "early": 0.5, "liked": 1.5}
NAMES = {"fit": "how well it suits you", "seniority": "how senior it is", "field": "the field", "visa": "whether they sponsor a visa", "fresh": "how new the posting is", "pay": "whether the pay is stated",
         "early": "how early the company is", "liked": "what you said you like"}
_TOP = re.compile(r"\bfound(?:ing|er)|\bco-?founder|\bcto\b|chief|\bhead\b|\bvp\b|vice president", re.I)
_LEADS = re.compile(r"\blead\b|\bprincipal\b|\bdirector\b|\bstaff\b|\bmanager\b", re.I)
_MORE = re.compile(r"^(SCORE|REASON)\s*:\s*(.*)$", re.I)
_OF_THEM = re.compile(r"\b(?:person|their|candidate|match\w*|suit\w*|fits?|experience\w*|background)\b", re.I)     # a reason is about the role. What it says of the person stands on no page
_VISA = {"visa sponsorship offered": 1.0, "no US work authorization needed": 1.0, "no visa sponsorship": 0.0, "US work authorization asked, sponsorship not stated": 0.2}
_WIDER = {"crypto": ("crypto", "blockchain", "web3", "defi", "nft", "cryptocurrency"), "defense": ("defense", "defence", "military", "weapons"), "gambling": ("gambling", "betting", "casino"),
          "adtech": ("adtech", "advertising"), "ai": ("ai", "llm", "machine learning", "artificial intelligence"), "health": ("health", "healthcare", "clinical", "medical"),
          "fintech": ("fintech", "payments", "banking", "financial")}


def _forms(term: str) -> tuple[str, ...]:
    plain = term.lower().strip()
    return next((v for k, v in _WIDER.items() if plain in (k, *v)), (plain,))


def _says(term: str, text: str) -> int:
    return sum(len(re.findall(rf"(?<![\w-]){re.escape(w)}(?:s|es)?(?![\w-])", text, re.I)) for w in _forms(term))


def speaks_of(term: str, page: Mapping) -> bool:
    """Whether a posting is about something: its title, its company or what the company says of itself names it, or its words do twice. A
    posting that names it once in passing is not."""
    return bool(_says(term, f"{page['title']}\n{page.get('company', '')}\n{page.get('about', '')}")) or _says(term, page.get("text", "")) >= 2


def refused(profile: Mapping, page: Mapping) -> str:
    """The hard rules of the person, by code: "ruled_out", or nothing."""
    if any(speaks_of(x, page) for x in profile["dealbreakers"]):
        return "ruled_out"
    return "ruled_out" if any(_lacks(x, page) for x in profile["must_haves"]) else ""


def _lacks(term: str, page: Mapping) -> bool:
    """A must that the posting does not meet. Of visas only a clear no counts: most postings say nothing about them, and the line then says so."""
    if re.search(r"\bvisas?\b|\bsponsor", term, re.I):
        return (page.get("visa") or facts.visa(page["text"]))[0] in ("no_sponsorship", "citizens_only")
    return not _says(term, f"{page['title']}\n{page.get('location', '')}\n{page.get('workplace', '')}\n{page['text']}")


async def judge(ask: Callable[..., Awaitable[str]], r: s.Routine, page: dict, rubric: tuple[str, ...], about: str) -> dict:
    """{builds, location, fits, why, points, reason}. What the model leaves out, or says without the page, is missing. {}: it did not answer."""
    told = (f"What the person asks for, and what they told about themselves:\n{r.task}\n{r.about}\n{about}\n\nThe points:\n" + "\n".join(f"- {x}" for x in rubric)
            + f"\n\nThe title of the page: {page['title']}\nWhere it says it is: {page['location'] or 'see the passage'}")
    try:
        said = await ask("scout_item", f"{prompts.get('scout_item')}{TASK}{told}", passages=f"[1] {page['text'][:research.PASSAGE_CHARS]}", timeout_s=research.JUDGE_S, most=220)
    except ModelFailed as exc:
        research.log.info("scout: a page was not judged error=%s", exc.code)
        return {}
    out = research.read_judgement(said, page)
    more = {m[1].upper(): m[2].strip("\"' ") for line in _lines(said) if (m := _MORE.match(line.replace("**", "")))}
    if (m := re.match(r"\d{1,2}", more.get("SCORE", ""))) and out.get("why") != "place":       # the place is code's to judge, and points for it are not points for the role
        out["points"] = min(10, int(m[0]))
    reason = facts._said(more.get("REASON", ""))
    if reason and len(reason) <= 160 and not _OF_THEM.search(reason) and facts.grounded(reason, f"{page['title']}\n{page['text']}\n{page['location']}"):
        out["reason"] = reason
    return out


def features(profile: Mapping, w: research.Wanted, title: str, fields: Mapping, judged: Mapping, posted_at: datetime | None, now: datetime, source: str) -> dict[str, float]:
    age = (now - posted_at).days if posted_at else None
    stage = str(fields.get("stage", "")).lower()
    likes = profile["targets"].get("likes", [])
    return {
        "fit": judged["points"] / 10 if "points" in judged else 0.6 if judged.get("fits") else 0.4,
        "seniority": 0.2 if "new grad" in str(fields.get("experience", "")).lower() else 1.0 if _TOP.search(title) else 0.7 if _LEADS.search(title) else 0.3,
        "field": min(1.0, len(set(w.terms) & set(offline.terms(f"{title} {fields.get('builds', '')}"))) / 2),
        "visa": _VISA.get(str(fields.get("visa", "")), 0.5),
        "fresh": 0.3 if age is None else 1.0 if age <= w.days else 0.7 if age <= 14 else 0.5 if age <= 31 else 0.2,
        "pay": 0.0 if facts.NOT_STATED in str(fields.get("pay", facts.NOT_STATED)) else 1.0,
        "early": 1.0 if re.search(r"seed|yc |early|stealth", stage) else 0.7 if "series a" in stage else 0.4 if facts.NOT_STATED in stage else 0.2,
        "liked": min(1.0, sum(bool(_says(x, source)) for x in likes)) if likes else 0.5,
    }


def twins(a: Mapping, b: Mapping) -> bool:
    """Whether two finds are one job, seen on two sites: the same title, and the same pay and share that both state, or the same company."""
    if set(offline.terms(a["title"])) != set(offline.terms(b["title"])):
        return False
    one, two = a["fields"], b["fields"]
    stated = [k for k in ("pay", "equity") if all(facts.figures(x.get(k, "")) for x in (one, two))]
    alike = [sorted(float(n) * (1_000 if re.search(r"\d\s?k\b", x[k], re.I) else 1) for n in facts.figures(x[k])) for k in stated for x in (one, two)]
    names = [re.sub(r"[^a-z0-9]", "", str(x.get("company", "")).lower()) for x in (one, two)]
    same_name = bool(names[0] and names[1]) and (names[0] == names[1] or len(min(names, key=len)) >= 4 and (names[0].startswith(names[1]) or names[1].startswith(names[0])))
    # Two companies are two jobs, however alike they are paid. Of a page of the web only its site is known ("jobs.example"), and that is no company.
    if all(names) and not same_name and not any("." in str(x.get("company", "")) for x in (one, two)):
        return False
    if len(stated) == 2 and alike[0] == alike[1] and alike[2] == alike[3]:
        return True
    return same_name and all(alike[i] == alike[i + 1] for i in range(0, len(alike), 2))


def points(had: Mapping[str, float], weights: Mapping[str, float]) -> float:
    whole = {k: usual * float(weights.get(k, 1.0)) for k, usual in USUAL.items()}
    return round(100 * sum(whole[k] * had.get(k, 0.5) for k in whole) / sum(whole.values()), 1)
