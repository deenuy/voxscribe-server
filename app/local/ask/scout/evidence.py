"""The words of the page behind each fact (docs/career-scout.md). By rule: a fact is looked for in the page, sentence by sentence, and the
sentence is kept with it. A fact for which there is no sentence is taken back and told as "not stated". No model, no network, no row."""
from __future__ import annotations

import re
from collections.abc import Mapping

from app.local.ask import offline
from app.local.ask.routines import facts

QUOTE_CHARS = 220
FACTS = ("pay", "equity", "builds", "stage", "location", "visa")
_LEAD = re.compile(r"^(?:pay|equity|visa|stage|location|posted)\s+", re.I)
_VISA = {"visa sponsorship offered": (facts._SPONSOR,), "no visa sponsorship": (facts._NO_SPONSOR,), "US work authorization asked, sponsorship not stated": (facts._AUTHORIZED,),
         "US citizens only": (facts._CITIZENS,), "no US work authorization needed": ()}
_VISA_FIELD = re.compile(r"^visa(?: sponsorship)?:?\s*\S.*$|^visa sponsorship\s*\n.*$", re.I | re.M)      # what a board prints in a field of its own


_PLACED = re.compile(r"\b(?:located|location|based|offices?|headquarter\w*|hq|in[- ]person|in[- ]office|on[- ]?site|remote(?:ly)?|hybrid|relocat\w+|position in|role in|(?:work|join|live) (?:us )?(?:in|from))\b", re.I)
_APPLICANT = re.compile(r"\b(?:you|your|you've|you'll|you're|candidates?|applicants?)\b", re.I)


def _cut(words: str) -> str:
    words = " ".join(words.split())
    return words if len(words) <= QUOTE_CHARS else words[:QUOTE_CHARS].rsplit(" ", 1)[0]


def _speaks_of_it(name: str, value: str, sentence: str, company: str) -> bool:
    """Whether a sentence speaks of the company or of this offer, and not of the person who applies, a customer or another company. A field of
    the site stands on a line by itself, and it is about this offer."""
    if " ".join(sentence.split()).strip(" .") == " ".join(value.split()):
        return True
    if name == "stage":
        return facts.stage(sentence, company).lower() == value.lower()
    if name == "pay":
        return facts._NOT_PAY.search(sentence) is None
    if name == "location":
        return _PLACED.search(sentence) is not None
    return name != "builds" or _APPLICANT.search(sentence.replace("’", "'")) is None


def quote(name: str, value: str, source: str, company: str = "") -> str:
    """The sentence of the page that says it. "": there is none, and then it may not be told."""
    if name == "visa":
        rules = _VISA.get(value, ())
        found = next((s for s in facts.sentences(source) if any(rule.search(s) for rule in rules)), "")
        found = found or next((m[0] for rule in rules if (m := rule.search(source))), "")          # "U.S." ends no sentence
        return _cut(found or (m[0] if (m := _VISA_FIELD.search(source)) else ""))
    if name == "equity" and "%" not in value:
        return _cut(next((s for s in facts.sentences(source) if facts._EQUITY.search(s)), ""))
    said = _LEAD.sub("", value)
    figures, words, best, most = facts.figures(said), set(offline.terms(said)), "", 0
    for s in facts.sentences(source):
        if not _speaks_of_it(name, value, s, company):
            continue
        plain = s.replace(",", "")
        if any(f not in plain for f in figures):
            continue
        score = len(words & set(offline.terms(s))) + (len(figures) if figures else 0)
        if score > most:
            best, most = s, score
    return _cut(best) if most and (figures or most >= max(1, len(words) // 3)) else ""


def quotes(fields: Mapping[str, str], source: str, company: str = "") -> dict[str, str]:
    """fact -> its sentence, for every fact that is stated."""
    return {name: found for name in FACTS if (value := fields.get(name, "")) and facts.NOT_STATED not in value.replace("share not stated", "").replace("sponsorship not stated", "")
            and (found := quote(name, value, source, company))}


def unsupported(item: Mapping) -> list[str]:
    """The facts of a find that are told and have no sentence behind them."""
    has = item.get("quotes") or {}
    return [name for name in FACTS if (value := item["fields"].get(name, "")) and facts.NOT_STATED not in value.replace("share not stated", "").replace("sponsorship not stated", "") and not has.get(name)]
