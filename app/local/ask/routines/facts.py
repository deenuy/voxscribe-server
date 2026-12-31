"""What a page itself says, read by rule, and the result in its form (VOX-GOL-005).

Pay, equity, the stage of a company and what it says about visas are copied from the words of the page, or written as "not stated".
No model writes them, so none can be made up. The one sentence a model writes is compared with the page before it is kept
(`grounded`). Every figure of a finished line is looked for in the page once more (`settle`), and every link of the result has to be one
that was opened in this run (`only_checked`).

No model, no network, no row.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from app.local.ask import offline

NOT_STATED = "not stated"
FIELDS = ("pay", "equity", "builds", "stage", "location", "visa", "posted")
TEMPLATE = "{intro}\n- [{title} at {company}]({url}), {pay}, {equity}, {builds}, {stage}, {location}, {visa}\n{closing}"
TEMPLATE_CHARS = 1_200

_MONEY = r"(?:US\$|CA\$|C\$|A\$|\$|USD ?|CAD ?|£|€)\s?\d{2,3}(?:[,.]\d{3})*(?:\.\d+)?\s?[kK]?\b"
_PAY = re.compile(rf"{_MONEY}(?:\s*(?:-|–|—|to|and)\s*(?:{_MONEY}|\d{{2,3}}(?:,\d{{3}})*\s?[kK]?\b))?(?!\s?(?:m|mm|mn|million|b|bn|billion)\b)", re.I)
_PAY_SAID = re.compile(r"\b(?:salar\w+|compensation|pay|paid|base|wages?|OTE|annual(?:ly)?|per (?:year|annum)|a year|yearly)\b|/\s?(?:yr|year)\b", re.I)
_NOT_PAY = re.compile(r"\b(?:revenue|turnover|sales of|gr(?:ew|own|owth|owing)|ARR|run rate|rais(?:ed|ing)|valuation|funding|ago|scaled)\b", re.I)
_SHARE = r"(?:\d+(?:\.\d+)?\s?%?\s*(?:-|–|—|to)\s*)?\d+(?:\.\d+)?\s?%"        # "1% to 4%", and "1-4%" as well: its end alone would be told as the whole
_EQUITY_SHARE = re.compile(rf"({_SHARE})\s*(?:of\s+|in\s+)?(?:(?:founding|founder|founders'?|early|company|startup|meaningful)\s+)?(?:equity|ownership)|(?:equity|ownership)[^.\n%]{{0,40}}?({_SHARE})", re.I)
_AT_THE_OFFICE = re.compile(r"\b(?:in[- ]person|on[- ]?site|in[- ]office|in (?:the|our) (?:\w+ )?office)\b(?!\s+(?:interview|visit|meeting|event|final|round|with (?:our |the )?(?:customer|client)))", re.I)
_EQUITY = re.compile(r"\b(?:equity|stock options?|RSUs?|ownership stake)\b", re.I)
_US = r"(?:u\.?s\.?a?\.?|united states|american)"
_CITIZENS = re.compile(rf"\b{_US} citizens?(?:hip)?\b[^.\n]{{0,40}}\b(?:required|only|must)\b|\bmust be an? {_US} citizen\b|\b{_US} citizens only\b"
                       r"|\bsecurity clearance\b[^.\n]{0,30}\brequired\b|\b(?:active|current) (?:secret|top secret|ts/sci)\b", re.I)
_NOT = r"(?:not|unable to|cannot|can't|can not|won't|will not|do not|does not|don't|doesn't|no|never|neither)"
_HELP = r"visa (?:support|assistance|help|sponsoring)|immigration (?:support|assistance|help)"
_NO_SPONSOR = re.compile(rf"\b{_NOT}\b[^.\n]{{0,50}}\b(?:sponsor(?:ship|ing|ed|s)?|{_HELP})\b|\bwithout (?:the need for |requiring |needing )?(?:visa |employer |any )?sponsor(?:ship|ing)\b", re.I)
_SPONSOR = re.compile(r"\bsponsor(?:ship|ing|ed|s)?\b[^.\n]{0,40}\b(?:visas?|available|offered|provided|possible|h-?1b|tn|work permits?)\b"
                      r"|\b(?:visas?|h-?1b|tn|immigration|work permits?)\b[^.\n]{0,40}\bsponsor(?:ship|ing|ed|s)?\b"
                      r"|\bwe (?:do |can |will |are able to |are happy to |gladly )?sponsor\b"
                      rf"|\b(?:help|assist|support)(?:s|ing)? (?:you )?with (?:your |the |a )?(?:visas?|immigration|work permits?)\b|\b(?:{_HELP})\b", re.I)
_AUTHORIZED = re.compile(rf"\b(?:authori[sz]ed|eligible|permitted)\b[^.\n]{{0,20}}\bto work in the {_US}\b", re.I)
_STAGE = re.compile(r"\b(pre-?seed|seed(?:-| )(?:stage|round|funded|funding)|series [A-H]\b|stealth|bootstrapped|early[- ]stage|growth[- ]stage|publicly traded|YC [SWFX]\d{2}|Y Combinator)", re.I)
_JUNIOR = re.compile(r"\b(?:intern(?:ship)?|junior|jr\.?|new grad(?:uate)?|graduate|entry[- ]level|associate|apprentice(?:ship)?|trainee)\b", re.I)
_GONE = re.compile(r"\b(?:no longer (?:available|accepting|open|active|exists?)|(?:position|role) has been filled|(?:job|posting|position|role|listing) (?:has |is )?(?:been )?(?:closed|expired|removed|filled)"
                   r"|page (?:was )?not found|404)\b", re.I)
_BUILDS = re.compile(r"\b(?:we(?: are|'re|’re)? build(?:ing)?|is building|builds|our (?:platform|product|mission)|is (?:a|an|the) [^.\n]{0,60}(?:platform|company|startup|lab))\b", re.I)
_NOT_BUILDS = re.compile(r"\b(?:you|your|offer|visa|salary|benefits?|apply|applicants?|candidates?|interview)\b", re.I)
_FIGURE = re.compile(r"\d[\d,.]*\d|\d")
_LINK = re.compile(r"\[([^\]\n]*)\]\(([^)\s]+)\)")
_PLACE = re.compile(r"\{(\w+)\}")


# What a job site prints in fields of its own beside the words of the offer: "$60k - $80k, 15% - 30%", "Visa Sponsorship / Available".
_OTHERS = re.compile(r"^(?:similar|related|recommended|other|more) (?:jobs|roles|positions|openings)\b(?: (?:at|you|like|in)\b.*)?$", re.I | re.M)
_SHARE_BESIDE = re.compile(rf"^{_MONEY}[^\n%]{{0,30}}[•·|,]\s*({_SHARE})", re.I | re.M)
_VISA_FIELD = re.compile(r"^visa sponsorship:?\s*(not available|not offered|available|offered|yes|no)\s*$", re.I | re.M)
_YEARS_FIELD = re.compile(r"^\W*(\d{1,2}\+?) years? of exp(?:erience)?\s*$", re.I | re.M)
_ROUND_FIELD = re.compile(r"^(pre-?seed|seed|series [a-h])\s*[-–]\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\.? \d{4}\s*$", re.I | re.M)      # the last round, with its month
_WHERE_FIELD = re.compile(r"^remote work policy:?\s*(onsite or remote|remote only|in office|onsite|hybrid)\b", re.I | re.M)
_WHERE = {"onsite or remote": "remote possible", "remote only": "remote", "in office": "on site", "onsite": "on site", "hybrid": "hybrid"}


def beside(shown: str) -> dict:
    """{equity, visa, visa_said, stage, experience, workplace} as the page shows them in fields of its own. `visa_said`: the page's words for it. Only the part about this offer is read: the pay and
    the share of the other offers below it are not this one's."""
    ends = [m.start() for m in _OTHERS.finditer(shown) if m.start() > 400]
    shown = shown[:min(ends, default=len(shown))]
    share, help_, years, where = (x.search(shown) for x in (_SHARE_BESIDE, _VISA_FIELD, _YEARS_FIELD, _WHERE_FIELD))
    told = None
    if help_:
        told = ("no_sponsorship", "no visa sponsorship") if help_[1].lower().startswith("no") else ("sponsorship", "visa sponsorship offered")
    return {"equity": _said(share[1]) if share else "", "visa": told, "visa_said": _said(help_[0]) if help_ else "", "stage": _said(round_[1]) if (round_ := _ROUND_FIELD.search(shown)) else "", "experience": f"{years[1]} years" if years else "", "workplace": _WHERE[where[1].lower()] if where else ""}


def _said(words: str) -> str:
    return " ".join(re.sub(r"\s*[–—]\s*", " - ", words).split()).strip(" ,;:")        # a long dash of the page is written as a plain one


def _amount(money: str) -> float:
    digits = re.sub(r"[^\d.kK]", "", money.replace(",", ""))
    try:
        return float(digits.rstrip("kK").rstrip(".") or 0) * (1_000 if digits[-1:] in ("k", "K") else 1)
    except ValueError:
        return 0.0


def pay(text: str, stated: str = "") -> str:
    """The pay as the board states it in a field of its own, else the first amount of a year's pay in the words of the page: one whose sentence
    speaks of pay, or that stands on a line by itself. Not a turnover, and not the pay of the other offers that a job site lists below."""
    if stated.strip():
        return f"pay {_said(stated)}"
    for m in _PAY.finditer(text):
        if _amount(re.split(r"-|–|—|\bto\b|\band\b", m[0])[0]) < 20_000:
            continue
        around = text[slice(*_sentence(text, m.start()))]
        alone = len(re.findall(r"[^\W\d_]{2,}", _PAY.sub(" ", around))) <= 3
        if _NOT_PAY.search(around) is None and (alone or _PAY_SAID.search(around)):
            return f"pay {_said(m[0])}"
    return f"pay {NOT_STATED}"


_ENDS = re.compile(r"^(\d+(?:\.\d+)?)\s*(-|to)\s*(?=\d)")           # "1 - 4%" is "1% - 4%"


def equity(text: str, stated: str = "") -> str:
    if m := _EQUITY_SHARE.search(text):
        share = _ENDS.sub(r"\1% \2 ", _said(m[1] or m[2]))
        return f"equity {share}"
    return "equity offered, share not stated" if _EQUITY.search(f"{text}\n{stated}") else f"equity {NOT_STATED}"


def _sentence(text: str, at: int) -> tuple[int, int]:
    """Where the sentence around a place in the text begins and ends."""
    left = max(text.rfind(mark, 0, at) for mark in (". ", "\n", "! ", "? ")) + 1
    return left, min((end for mark in (". ", "\n", "! ", "? ") if (end := text.find(mark, at)) >= 0), default=len(text))


def visa(text: str) -> tuple[str, str]:
    """(a code, the words). The codes: citizens_only, no_sponsorship, sponsorship, authorization, not_stated. A yes is one that does not
    stand in a sentence that says no. A page that says yes in one place and no in another is in doubt, and then nothing is stated."""
    if _CITIZENS.search(text):
        return "citizens_only", "US citizens only"
    no = [_sentence(text, m.start()) for m in _NO_SPONSOR.finditer(text)]
    yes = any(not any(left <= m.start() < right for left, right in no) for m in _SPONSOR.finditer(text))
    if no and yes:
        return "not_stated", f"visa {NOT_STATED}"
    if no:
        return "no_sponsorship", "no visa sponsorship"
    if yes:
        return "sponsorship", "visa sponsorship offered"
    if _AUTHORIZED.search(text):
        return "authorization", "US work authorization asked, sponsorship not stated"
    return "not_stated", f"visa {NOT_STATED}"


# Of whom a sentence speaks before it names a stage. With one of these it is the person who applies, a customer, an investor or another company,
# or a round that is still to come.
_OF_OTHERS = re.compile(r"\b(?:you|your|yours|you've|you're|you'll|i|experience\w*|worked|work|working|background|previous(?:ly)?|prior|former(?:ly)?|candidates?|applicants?|someone|who|that|customers?|clients?|users?|founders|"
                        r"investors?|invest\w*|funds?|portfolio|companies|startups|help\w*|serv(?:e|es|ing)|support\w*|partner\w*|other|for|with|at|from|like|to|will|plan\w*|next|before|soon)\b", re.I)
_NOT_A_COMPANY = re.compile(r"^[\s-]*(?:[\w-]+\s+){0,2}?(?:experience|environments?|background|mindset|founders?|customers?|clients?|investors?|companies|startups|engineers?|employees?|hires?|MVP|products?|roles?)\b", re.I)
_A_COMPANY = re.compile(r"^[\s-]*(?:[\w&/-]+\s+){0,4}?(?:startup|company|team|business|lab|studio)\b", re.I)


def _names(company: str) -> list[str]:
    """What the page may call the company: its name, and the first word of it. A short first word, as in "The ...", is no name."""
    whole = " ".join((company or "").split())
    return [whole, *(x for x in whole.split()[:1] if len(x) > 3 and x != whole)] if len(whole) > 2 else []


def _of_the_company(before: str, after: str, company: str) -> bool:
    """Whether a stage is said of the company itself: "we are an early-stage startup", "Northwind raised its Series A", "Seed stage robotics
    company", "Stage: Seed", or the stage alone on its line. Anything else is not clear, and then it is not stated."""
    if _OF_OTHERS.search(before) or _NOT_A_COMPANY.search(after):
        return False
    itself = "|".join(["we", "we're", "we've", "our", "the company", *(re.escape(name) for name in _names(company))])
    if re.search(rf"(?<!\w)(?:{itself})(?!\w)(?:[^.;:]|\.(?=\d)){{0,60}}$|^\W*(?:recently |just )?(?:raised|closed|announced|secured|backed by)\b(?:[^.;:]|\.(?=\d)){{0,60}}$|\b(?:stage|funding|round)\s*:\s*$", before, re.I):
        return True
    if re.fullmatch(r"\W*(?:(?:as )?an?|the)?\W*", before, re.I) is None:
        return False
    return _A_COMPANY.search(after) is not None or len(re.findall(r"[^\W\d_]{2,}", after)) <= 1


def stage(text: str, company: str = "") -> str:
    """The stage of the company, where the page says it of the company."""
    m = None
    for found in _STAGE.finditer(text):
        left, right = _sentence(text, found.start())
        if _of_the_company(text[left:found.start()].replace("’", "'"), text[found.end():right], company):
            m = found
            break
    return f"{_said(m[1])[:1].upper()}{_said(m[1])[1:]}" if m else f"stage {NOT_STATED}"


# How one works, said of the work itself and not of a skill, a customer's building or a way to talk.
_HYBRID = re.compile(r"\bhybrid\s+(?:[\w-]+\s+){0,2}?(?:work\w*|model|role|position|job|schedule|team|setup|set-up|policy|arrangement|environment|office)\b|\b(?:role|position|job|team|we're|we are)\s+(?:is\s+|are\s+)?(?:an?\s+)?hybrid\b"
                     r"|^\W*hybrid\b\s*(?:$|[-(,|·•:]|in\b|\d)|[|·•,(]\s*hybrid\s*(?:$|[|·•,)])", re.I)
_SOME_DAYS = re.compile(r"\b(?:[1-4]|one|two|three|four)\+?\s*(?:x|times|days?)?\s*(?:a|per|each|/)\s*week\b|\b(?:once|twice)\s+(?:a|per)\s+week\b", re.I)
_OF_THE_WORK = re.compile(r"\b(?:work(?:s|ing)?|role|position|job|team|full[- ]?time|based|we're|we are|build(?:s|ing)?|location|together|happens|days? (?:a|per) week|days?/week)\b", re.I)
_ELSEWHERE = re.compile(r"\b(?:customers?|clients?|warehouses?|deploy\w*|commission\w*|install\w*|troubleshoot\w*|writing|written|communicat\w*|events?|lunch\w*|dinners?|meals?|snacks?|coffee)\b", re.I)


def workplace(text: str) -> str:
    """How one works there, from the words of a page that has no field for it: hybrid or on site. "": it does not say, or it says two things."""
    if re.search(r"\bremote(?:ly)?\b", text, re.I) is not None:
        return ""
    here = False
    for s in sentences(text.replace("’", "'")):
        if _HYBRID.search(s) and not re.search(r"\bno hybrid\b", s, re.I) or _AT_THE_OFFICE.search(s) and _SOME_DAYS.search(s):
            return "hybrid"
        for m in _AT_THE_OFFICE.finditer(s):
            near = s[max(0, m.start() - 40):m.end() + 30]
            here = here or _ELSEWHERE.search(near) is None and (_OF_THE_WORK.search(s) is not None or len(s.split()) <= 6)
    return "on site" if here else ""


def junior(title: str) -> bool:
    return _JUNIOR.search(title) is not None


def gone(text: str) -> bool:
    """A page that says of itself that it is closed, at its beginning."""
    return _GONE.search(text[:1_500]) is not None


def sentences(text: str) -> list[str]:
    return [s for x in re.split(r"(?<=[.!?])\s+|\n", text) if (s := _said(x))]


def builds(text: str) -> str:
    """The first sentence of the page that says what the company makes, in the page's own words."""
    for s in sentences(text[:6_000]):
        if 30 <= len(s) <= 260 and _BUILDS.search(s) and not _NOT_BUILDS.search(s):
            return s.rstrip(".")
    return f"what they build is {NOT_STATED}"


def figures(words: str) -> list[str]:
    return [m.replace(",", "") for m in _FIGURE.findall(words)]


def grounded(sentence: str, text: str) -> bool:
    """Whether a sentence that a model wrote says only what the page says: its figures stand there, and most of its words."""
    words, plain = offline.terms(sentence), text.replace(",", "")
    if not words or any(f not in plain for f in figures(sentence)):
        return False
    page = set(offline.terms(text))
    return sum(w in page for w in words) >= 0.75 * len(words)


def settle(fields: Mapping[str, str], source: str) -> tuple[dict[str, str], int, int]:
    """(the fields with every figure found in the source, how many figures were looked for, how many fields were taken back)."""
    plain, kept, looked, back = source.replace(",", ""), {}, 0, 0
    for name, value in fields.items():
        found = figures(value)
        looked += len(found)
        if all(f in plain for f in found):
            kept[name] = value
        else:
            kept[name], back = f"{name} {NOT_STATED}", back + 1
    return kept, looked, back


# ── the form ─────────────────────────────────────────────────────────────────


def _for_link(words: str) -> str:
    return _said(words).replace("[", "(").replace("]", ")")


def _address(url: str) -> str:
    return url.replace("(", "%28").replace(")", "%29").replace(" ", "%20")


def _filled(line: str, values: Mapping[str, str]) -> str:
    """Each place once. What a value holds is never read as a place."""
    return _PLACE.sub(lambda m: values.get(m[1], m[0]), line)


def render(template: str, items: Sequence[Mapping[str, str]], *, intro: str, closing: str, more: Mapping[str, str] | None = None) -> str:
    """The result: the lines before the line of a find, that line once for each find, and the lines after it. A form without such a
    line is taken as the opening words, and the usual line and closing follow."""
    lines = (template.strip() or TEMPLATE).splitlines()
    at = next((i for i, x in enumerate(lines) if "{url}" in x or "{title}" in x), None)
    if at is None:
        usual = TEMPLATE.splitlines()
        lines, at = [*lines, *usual[1:]], len(lines)
    around = {"intro": intro, "closing": closing, "count": str(len(items)), **(more or {})}
    out = [_filled(x, around) for x in lines[:at]]
    for item in items:
        values = {**{name: f"{name} {NOT_STATED}" for name in FIELDS}, **item, "title": _for_link(item["title"]), "company": _for_link(item.get("company", "")), "url": _address(item["url"])}
        out.append(_filled(lines[at], values))
    out += [_filled(x, around) for x in lines[at + 1:]]
    return "\n".join(x for x in out if x.strip())


def only_checked(text: str, urls: Sequence[str]) -> tuple[str, int, int]:
    """(the text in which every link is one of `urls`, how many links it has, how many were taken out). A link that was not opened in
    this run keeps its words and loses its address."""
    known, kept, out = {_address(u) for u in urls}, 0, 0

    def one(m: re.Match) -> str:
        nonlocal kept, out
        if m[2] in known:
            kept += 1
            return m[0]
        out += 1
        return m[1]

    return _LINK.sub(one, text), kept, out


def for_chat(text: str, numbers: Mapping[str, int]) -> str:
    """The same for a conversation of Ask, which shows no address in an answer: the name in bold, and the number of its source."""
    return _LINK.sub(lambda m: f"**{m[1]}** [{numbers[m[2]]}]" if m[2] in numbers else m[1], text)
