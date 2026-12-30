"""What a routine found, to be heard (VOX-GOL-005). Every sentence is made here by code from the finds as they were kept, so nothing
is said that the result does not hold. No address, no symbol and no mark of layout; money as one says it ("220 to 290 thousand
dollars"); a brief of at most three finds in about half a minute (`WORDS`), and more on one find when the person asks for it.

No model, no network, no row.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from app.local.ask.routines.facts import NOT_STATED

WORDS = 70                              # of a brief: about thirty seconds
MORE_WORDS = 60
TOP = 3
ORDINALS = ("first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")
NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_CURRENCIES = ((r"CA\$|C\$|CAD", "Canadian dollars"), (r"A\$|AUD", "Australian dollars"), (r"£|GBP", "pounds"), (r"€|EUR", "euros"), (r"\$|USD", "dollars"))
_AMOUNT = re.compile(r"(\d{1,3}(?:[,.]\d{3})+|\d+(?:\.\d+)?)\s?([kKmM])?\b")
_PLAIN = re.compile(r"[^\w\s,.'’-]", re.UNICODE)
_BATCHES = {"W": "winter", "S": "summer", "X": "spring", "P": "spring", "F": "fall"}
_COUNTRY = re.compile(r",\s*(?:[A-Z]{2}|California|United States|USA)(?=\s*(?:,|$))")        # "San Francisco, CA, US" is San Francisco
_SPAN = re.compile(r"\s*[-–—]\s*")


def count(n: int) -> str:
    return NUMBERS[n] if 0 <= n < len(NUMBERS) else str(n)


def counted(n: int, word: str = "") -> str:
    """"five new roles", "one new role", "three new finds"."""
    word = clean(word) or "finds"
    return f"{count(n)} new {word[:-1] if n == 1 and word.endswith('s') and len(word) > 2 else word}"


def clean(words: str) -> str:
    """For the ear: no address, nothing in brackets, no symbol."""
    words = re.sub(r"https?://\S+|www\.\S+|\([^)]*\)|\[[^\]]*\]", " ", str(words or ""))
    words = words.replace("&", " and ").replace("+", " plus ").replace("/", " ").replace("_", " ").replace("–", " ").replace("—", " ")
    return " ".join(_PLAIN.sub(" ", words).split()).strip(" ,.-")


def _size(digits: str, unit: str) -> float:
    whole = digits.replace(",", "") if re.fullmatch(r"\d{1,3}(?:[,.]\d{3})+", digits) is None else re.sub(r"[,.]", "", digits)
    return float(whole) * {"k": 1_000, "m": 1_000_000}.get(unit.lower(), 1)


def _said(amount: float) -> tuple[str, str]:
    """(the number, its unit): 290000 is ("290", "thousand")."""
    if amount >= 1_000_000:
        return f"{amount / 1_000_000:.1f}".rstrip("0").rstrip("."), "million"
    return (f"{round(amount / 1_000)}", "thousand") if amount >= 1_000 else (f"{amount:g}", "")


def money(value: str) -> str:
    """"$220K - $290K" is "220 to 290 thousand dollars". "": the words hold no amount."""
    amounts = [x for d, u in _AMOUNT.findall(value) if (x := _size(d, u)) >= 1_000 or "hour" in value.lower()][:2]
    if not amounts:
        return ""
    currency = next((name for mark, name in _CURRENCIES if re.search(mark, value)), "")
    (low, unit), (high, high_unit) = _said(amounts[0]), _said(amounts[-1])
    span = f"{low} {unit}".strip() if len(amounts) == 1 or (low, unit) == (high, high_unit) else f"{low} to {high} {high_unit}".strip() if unit == high_unit else f"{low} {unit} to {high} {high_unit}"
    return " ".join(x for x in (span, currency, "an hour" if "hour" in value.lower() else "") if x)


def _stated(item: Mapping, name: str) -> str:
    value = str((item.get("fields") or {}).get(name) or "")
    return "" if NOT_STATED in value else value


def name_of(item: Mapping) -> str:
    company = clean(_stated(item, "company"))
    return f"{clean(item['title'])} at {company}" if company else clean(item["title"])


def _place(item: Mapping) -> str:
    where = clean(_COUNTRY.sub("", re.split(r"[;(|/]", _stated(item, "location"))[0]).strip(" ,"))
    return where if 0 < len(where.split()) <= 4 else ""


def _pay(item: Mapping) -> str:
    return money(_stated(item, "pay"))


def _visa(item: Mapping) -> str:
    said = _stated(item, "visa").lower()
    return "They sponsor visas." if said == "visa sponsorship offered" else "They do not sponsor visas." if said == "no visa sponsorship" else ""


def _one(item: Mapping, n: int, level: int, caveat: bool) -> str:
    """One find in a brief. `level`: 0 says the place, the pay and the visa, each level more says one less."""
    title = " ".join(clean(item["title"]).split()[:6]) if level > 3 else None
    head = f"{ORDINALS[n].capitalize()}, {name_of(item) if title is None else title}"
    place, pay, visa = _place(item), _pay(item), _visa(item)
    said = [f"{head}, in {place}." if place and level < 2 else f"{head}."]
    if pay and level < 3:
        said.append(f"Pay is {pay}.")
    if visa and level < 1 and (caveat or "not" not in visa):
        said.append(visa)
    return " ".join(said)


def _words(sentences: Sequence[str]) -> int:
    return sum(len(x.split()) for x in sentences)


def brief(items: Sequence[Mapping], *, in_chat: bool = True) -> list[str]:
    """The first three finds, each in a sentence or two, and where the rest is: at most WORDS words. One caveat at most."""
    top, n = list(items[:TOP]), len(items)
    if not top:
        return []
    opening = "Here it is." if n == 1 else f"Here are the first {count(len(top))}." if n > len(top) else "Here are both." if n == 2 else f"Here are all {count(n)}."
    rest = f"{'It is' if n == 1 else 'Both are' if n == 2 else f'All {count(n)} are'} in {'your chat' if in_chat else 'the app'}. Want more on {'it' if n == 1 else 'any of them'}?"
    for level in range(5):
        caveat_at = next((i for i, x in enumerate(top) if "not" in _visa(x)), None)
        said = [opening, *(_one(x, i, level, i == caveat_at) for i, x in enumerate(top)), rest]
        if _words(said) <= WORDS:
            return said
    return [opening, *(f"{ORDINALS[i].capitalize()}, {' '.join(clean(x['title']).split()[:5])}." for i, x in enumerate(top)), rest]


def more(item: Mapping, n: int) -> list[str]:
    """One find at length, when the person asks for it: what the page states, and nothing that it does not."""
    said = [f"The {ORDINALS[n]} one is {name_of(item)}."]
    builds = clean(_stated(item, "builds") or _stated(item, "about"))
    if builds and len(builds.split()) <= 28:
        said.append(f"What they do: {builds}.")
    where = ", ".join(x for x in (clean(part) for part in _COUNTRY.sub("", re.sub(r"\s*\(([^)]*)\)", r", \1", _stated(item, "location"))).replace(";", " and ").split(",")) if x)
    if where:
        said.append(f"It is in {where}.")
    if pay := _pay(item):
        said.append(f"Pay is {pay}.")
    visa = _visa(item) or ("They ask for US work authorization." if "authorization asked" in str((item.get("fields") or {}).get("visa") or "") else "")
    if visa:
        said.append(visa)
    equity = str((item.get("fields") or {}).get("equity") or "")
    equity = "" if equity.endswith(f"equity {NOT_STATED}") else equity
    if equity:
        share = clean(_SPAN.sub(" to ", re.sub(r"\d+\.\d+", lambda m: f"{float(m[0]):g}", equity.removeprefix("equity")).replace("%", " percent")))
        said.append("Equity is offered." if "offered" in equity else f"Equity is {share}.")
    if m := re.match(r"YC ([WSXFP])(\d{2})$", _stated(item, "stage")):
        said.append(f"The company was in Y Combinator's {_BATCHES[m[1]]} 20{m[2]} batch.")
    elif stage := clean(_stated(item, "stage")):
        said.append(f"The company's stage is {stage}.")
    if posted := clean(_stated(item, "posted").removeprefix("posted")):
        said.append(f"It was posted {posted}." if posted.endswith("ago") else f"It was posted on {posted}.")
    while len(said) > 2 and _words(said) > MORE_WORDS:
        said.pop()
    return said if len(said) > 1 else [*said, "The page states no more than that."]


def fine(sentences: Sequence[str], most: int = WORDS) -> bool:
    """Whether sentences keep the rules of speaking: within the words, no address, no symbol."""
    told = " ".join(sentences)
    return _words(sentences) <= most and "http" not in told and "www." not in told and re.search(r"[^\w\s,.'’?:-]", told) is None
