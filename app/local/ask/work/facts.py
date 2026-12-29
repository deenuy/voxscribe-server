"""What code checks and counts, so that no model has to be believed for it (VOX-WRK-004): whether the numbers of a statement stand in
the page it cites, and the sums of a market, with the sum written out."""
from __future__ import annotations

import re

_NUMBER = re.compile(r"(?<![\w.])([$€£]\s?)?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?(%|percent\b|trillion\b|billion\b|bn\b|b\b|million\b|mn\b|m\b|k\b|thousand\b|x\b|t\b)?", re.I)
REFS = re.compile(r"\s*\[(\d+(?:\s*,\s*\d+)*)\]")
_SCALE = {"trillion": 1e12, "t": 1e12, "billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "mn": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}


def refs_of(text: str) -> list[int]:
    return list(dict.fromkeys(int(n) for group in REFS.findall(text) for n in group.split(",")))


def _numbers(text: str) -> list[tuple[float, str, bool]]:
    """(with its scale, what it is: "%", "scaled" or "", whether it says something: a plain small number may be a count of ours)."""
    out = []
    for money, digits, unit in _NUMBER.findall(REFS.sub(" ", text)):
        unit = (unit or "").lower()
        kind = "%" if unit in ("%", "percent") else "scaled" if unit in _SCALE else ""
        out.append((float(digits.replace(",", "")) * _SCALE.get(unit, 1), kind, bool(money or unit) or float(digits.replace(",", "")) >= 10))
    return out


def count_numbers(text: str) -> int:
    return sum(1 for *_, says in _numbers(text) if says)


def numbers_stand_in(text: str, page: str) -> bool:
    """Every number of the statement stands in the page with the same size and the same meaning: "$3B" is there when it says "3 billion" or
    "3,000 million", and not when it says "3 million"; "30 percent" is there when it says "30%", and not when it says "30 firms"."""
    there = _numbers(page)
    def same(v: float, kind: str, t: float, other: str) -> bool:
        if (kind == "%") != (other == "%"):
            return False
        return abs(v - t) <= 0.006 * max(v, t) if "scaled" in (kind, other) else round(v, 4) == round(t, 4)       # only "$3B" is rounded: 2019 is not 2018
    return all(not says or any(same(v, kind, t, other) for t, other, _ in there) for v, kind, says in _numbers(text))


def money(value: float) -> str:
    """12_345_678 -> $12.3M"""
    for size, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if value >= size * 0.9995:
            n = value / size
            return f"${n:.0f}{unit}" if n >= 99.5 or abs(n - round(n)) < 0.05 else f"${n:.1f}{unit}"
    return f"${value:.0f}"


def market(size_usd: float, share_pct: float, customers: tuple[int, int], price: int) -> dict:
    """The part of a market that can be served, and what three years could bring. Shares, customers and price are assumptions."""
    share_pct = min(max(share_pct, 0.1), 40.0)
    low, high = sorted(max(1, int(c)) for c in customers)
    reach = size_usd * share_pct / 100
    ours = [min(c * price, reach) for c in (low, high)]
    return {"size": size_usd, "reach": reach, "ours": ours, "share": share_pct, "customers": [low, high], "price": price,
            "sum": f"{money(size_usd)} x {share_pct:g}% = {money(reach)}. {low:,} to {high:,} customers x ${price:,} a year = {money(ours[0])} to {money(ours[1])}"}


_SIZE = re.compile(r"(?:US)?\$\s?(\d[\d,]*(?:\.\d+)?)\s?-?(trillion|billion|bn|million|mn|b|m|t)\b|(?:USD|US\$)\s?(\d[\d,]*(?:\.\d+)?)\s?(trillion|billion|bn|million|mn|b|m|t)\b", re.I)


def sizes(page: str) -> list[float]:
    """The amounts of money that a page names, in dollars."""
    return [float((a or b).replace(",", "")) * _SCALE[(u or v).lower()] for a, u, b, v in _SIZE.findall(page)]


_AMOUNT = r"(?P<amount>(?:US\$|USD|\$)\s?\d[\d,]*(?:\.\d+)?\s?(?:trillion|billion|million|bn|mn)\b)"
_TOLD = tuple(re.compile(p, re.I) for p in (
    _AMOUNT + r"\s+(?:in|for|as of)\s+(?:the year\s+)?(?P<year>20\d\d)", r"\bin\s+(?P<year>20\d\d),?\s[^.;]{0,90}?\b(?:valued|estimated|accounted|worth|stood|was|is)\b[^.;]{0,30}?" + _AMOUNT, r"\((?P<year>20\d\d)\)\s*" + _AMOUNT))
_NAME = re.compile(r"^\W*(?:global |the |u\.?s\.? )*(?P<name>[A-Z][^:|,(]{2,70}?)\s+market\b", re.I)


def market_told(title: str, page: str, year: int) -> dict | None:
    """{name, amount, when}: the size of the market that a report is about, for the last year up to now. By code, because these reports put the size of today and the
    forecast into one sentence, and a sentence with a forecast is refused as a whole."""
    name = _NAME.match(title)
    found = [(int(m["year"]), " ".join(m["amount"].split())) for p in _TOLD for m in p.finditer(page) if year - 2 <= int(m["year"]) <= year]
    if name is None or not found:
        return None
    when, amount = max(found, key=lambda x: x[0])
    return {"name": " ".join(name["name"].split()), "amount": amount, "when": str(when)}


def same_firm(a: str, b: str) -> bool:
    """"Fivetran" is "Fivetran Reliability Monitor", and "Shift5" is not "SHIFT": the words of the shorter name begin the longer one."""
    x, y = sorted((re.findall(r"\w+", a.casefold()), re.findall(r"\w+", b.casefold())), key=len)
    return bool(x) and y[: len(x)] == x
