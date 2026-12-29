"""What code checks and counts, so that no model has to be believed for it (VOX-WRK-004): whether the numbers of a statement stand in
the page it cites, and the sums of a market, with the sum written out."""
from __future__ import annotations

import re

_NUMBER = re.compile(r"(?<![\w.])([$€£]\s?)?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?(%|percent\b|trillion\b|billion\b|bn\b|b\b|million\b|mn\b|m\b|k\b|thousand\b|x\b|t\b)?", re.I)
REFS = re.compile(r"\s*\[(\d+(?:\s*,\s*\d+)*)\]")
_SCALE = {"trillion": 1e12, "t": 1e12, "billion": 1e9, "bn": 1e9, "b": 1e9, "million": 1e6, "mn": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3}


def refs_of(text: str) -> list[int]:
    return list(dict.fromkeys(int(n) for group in REFS.findall(text) for n in group.split(",")))


def _numbers(text: str) -> list[tuple[float, float, bool]]:
    """(as it is written, with its scale, whether it says something: a plain small number may be a count of ours)."""
    out = []
    for money, digits, unit in _NUMBER.findall(REFS.sub(" ", text)):
        value = float(digits.replace(",", ""))
        out.append((value, value * _SCALE.get((unit or "").lower(), 1), bool(money or unit) or value >= 10))
    return out


def count_numbers(text: str) -> int:
    return sum(1 for *_, says in _numbers(text) if says)


def numbers_stand_in(text: str, page: str) -> bool:
    """Every number of the statement stands in the page, written in any scale: "$3B" is there when it says "3 billion"."""
    there = _numbers(page)
    plain, scaled = {round(v, 4) for v, _, _ in there}, [s for _, s, _ in there]
    return all(not says or round(v, 4) in plain or any(abs(s - t) <= 0.006 * max(s, t) for t in scaled) for v, s, says in _numbers(text))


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
