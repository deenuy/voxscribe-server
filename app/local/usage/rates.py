"""What a model's tokens cost. Pure, but for reading the operator's file once at the start.

A model on the owner's own machine costs nothing in money, whatever its name. For every other model the operator
gives the rate in a file (VOXSCRIBE_USAGE_RATES_FILE, docs/usage.md). No rate is shipped for a paid provider: a price
from memory would be wrong. A model without one has no known price, which is not the same as 0.

A rate is in units of the currency for each million tokens, so tokens times rate is the cost in millionths of a unit.
"""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path

LOCAL_VERSION = "local-1"
DEFAULT_CURRENCY = "USD"

_CURRENCY = re.compile(r"[A-Z]{3}")
_VERSION = re.compile(r"[A-Za-z0-9._-]{1,40}")
_FIELDS = {"provider", "model", "from", "in", "out", "cached"}


class BadRates(ValueError):
    """The file cannot be used; the text names what is wrong with it."""


@dataclass(frozen=True)
class Rate:
    provider: str
    model: str
    holds_from: date
    tokens_in: Decimal
    tokens_out: Decimal
    cached: Decimal


@dataclass(frozen=True)
class Price:
    """What a call cost. `micros` None: no price is known."""

    micros: int | None
    version: str | None
    currency: str | None


@dataclass(frozen=True)
class Card:
    version: str = LOCAL_VERSION
    currency: str = DEFAULT_CURRENCY
    rates: Sequence[Rate] = ()

    def rate(self, provider: str, model: str, day: date) -> Rate | None:
        """The rate that held on that day: the newest that had begun."""
        found = [r for r in self.rates if (r.provider, r.model) == (provider, model) and r.holds_from <= day]
        return max(found, key=lambda r: r.holds_from, default=None)

    def price(self, *, provider: str, model: str, own_machine: bool, at: datetime, tokens_in: int, tokens_out: int,
              cached: int | None) -> Price:
        if own_machine:
            return Price(0, LOCAL_VERSION, None)
        rate = self.rate(provider, model, at.astimezone(UTC).date())
        if rate is None:
            return Price(None, None, None)
        again = min(cached or 0, tokens_in)
        cost = (tokens_in - again) * rate.tokens_in + again * rate.cached + tokens_out * rate.tokens_out
        # Rounded up: many small calls must not add up to nothing, and a limit must not count too little.
        return Price(int(cost.to_integral_value(ROUND_CEILING)), self.version, self.currency)


def _amount(entry: dict, name: str, where: str) -> Decimal:
    try:
        value = Decimal(str(entry[name]))
    except (KeyError, InvalidOperation):
        raise BadRates(f"{where}: {name} has to be a price for a million tokens") from None
    if not value.is_finite() or value < 0:
        raise BadRates(f"{where}: {name} has to be 0 or more")
    return value


def _rate(entry, where: str) -> Rate:
    if not isinstance(entry, dict):
        raise BadRates(f"{where}: has to be an object")
    if unknown := set(entry) - _FIELDS:
        raise BadRates(f"{where}: {sorted(unknown)[0]} is not a field of a rate")
    for name in ("provider", "model"):
        if not isinstance(entry.get(name), str) or not entry[name].strip():
            raise BadRates(f"{where}: {name} is missing")
    try:
        holds_from = date.fromisoformat(entry["from"])
    except (KeyError, TypeError, ValueError):
        raise BadRates(f"{where}: from has to be a day, such as 2027-01-31") from None
    price_in = _amount(entry, "in", where)
    return Rate(entry["provider"].strip(), entry["model"].strip(), holds_from, price_in, _amount(entry, "out", where),
                _amount(entry, "cached", where) if "cached" in entry else price_in)


def read(path: str) -> Card:
    """The card in the operator's file, or the engine's own when no file is named."""
    if not path:
        return Card()
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except OSError as exc:
        raise BadRates(f"it cannot be read ({type(exc).__name__})") from None
    except ValueError:
        raise BadRates("it is not JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("rates"), list):
        raise BadRates("it has to be an object with version, currency and rates")
    version, currency = data.get("version"), data.get("currency")
    if not isinstance(version, str) or not _VERSION.fullmatch(version) or version == LOCAL_VERSION:
        raise BadRates("version has to be a short word of its own, such as 2027-01-31")
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        raise BadRates("currency has to be three capital letters")
    rates = [_rate(entry, f"rate {n}") for n, entry in enumerate(data["rates"], 1)]
    if len({(r.provider, r.model, r.holds_from) for r in rates}) != len(rates):
        raise BadRates("two rates are for the same model from the same day")
    return Card(version, currency, tuple(rates))
