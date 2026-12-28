"""What needs no engine: prices, periods, limits, the place a model runs in, and the shape of a metered provider."""
from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.local.usage import features, meter, rates, report
from app.local.usage.limits import Limit, Standing, begun

AT = datetime(2027, 1, 20, 12, tzinfo=UTC)
LOCAL = Path(__file__).resolve().parents[2] / "app" / "local"


def card(tmp_path, **changes) -> str:
    made = {"version": "2027-01", "currency": "USD", "rates": [
        {"provider": "acme", "model": "big", "from": "2027-01-01", "in": 0.3, "out": 2.5, "cached": 0.03},
        {"provider": "acme", "model": "big", "from": "2027-02-01", "in": 1, "out": 1}], **changes}
    file = tmp_path / "rates.json"
    file.write_text(json.dumps(made))
    return str(file)


def price(found: rates.Card, **changes) -> rates.Price:
    return found.price(**{"provider": "acme", "model": "big", "own_machine": False, "at": AT, "tokens_in": 1_000_000,
                          "tokens_out": 100_000, "cached": 200_000, **changes})


def test_a_cost_is_in_whole_millionths_with_cached_tokens_at_their_own_rate(tmp_path):
    # 800k at 0.30, 200k at 0.03 and 100k at 2.50 for a million: 0.24 + 0.006 + 0.25
    assert price(rates.read(card(tmp_path))) == rates.Price(496_000, "2027-01", "USD")


def test_a_small_call_is_never_worth_nothing(tmp_path):
    assert price(rates.read(card(tmp_path)), tokens_in=1, tokens_out=0, cached=None).micros == 1


def test_the_rate_is_the_one_that_held_on_the_day(tmp_path):
    found = rates.read(card(tmp_path))
    assert found.rate("acme", "big", date(2026, 12, 31)) is None
    assert found.rate("acme", "big", date(2027, 1, 31)).tokens_in == Decimal("0.3")
    later = found.rate("acme", "big", date(2027, 2, 1))
    assert (later.tokens_in, later.cached) == (1, 1)            # no cached rate given: the full one, never less


def test_a_price_that_is_not_known_is_not_nothing():
    assert price(rates.Card()) == rates.Price(None, None, None)
    assert price(rates.Card(), own_machine=True) == rates.Price(0, "local-1", None)


@pytest.mark.parametrize("changes", [
    {"currency": "dollars"}, {"version": ""}, {"version": "local-1"}, {"rates": {}},
    {"rates": [{"provider": "acme", "model": "big", "from": "soon", "in": 1, "out": 1}]},
    {"rates": [{"provider": "acme", "model": "big", "from": "2027-01-01", "in": -1, "out": 1}]},
    {"rates": [{"provider": "acme", "model": "big", "from": "2027-01-01", "out": 1}]},
    {"rates": [{"provider": "acme", "model": "big", "from": "2027-01-01", "in": 1, "out": 1, "extra": 1}]},
    {"rates": [{"provider": "acme", "model": "big", "from": "2027-01-01", "in": 1, "out": 1}] * 2},
])
def test_a_card_with_a_mistake_is_refused(tmp_path, changes):
    with pytest.raises(rates.BadRates):
        rates.read(card(tmp_path, **changes))


def test_a_file_that_is_not_there_is_refused_and_no_file_is_fine(tmp_path):
    with pytest.raises(rates.BadRates):
        rates.read(str(tmp_path / "none.json"))
    assert rates.read("") == rates.Card()


@pytest.mark.parametrize(("address", "model", "own"), [
    ("http://127.0.0.1:11434", "llama3.2", True), ("localhost:11434", "gemma4:12b", True), ("http://192.168.1.20:11434", "x", True),
    ("http://studio.local:11434", "x", True), ("http://host.docker.internal:11434", "x", True), ("http://[::1]:11434", "x", True),
    ("http://127.0.0.1:11434", "big:cloud", False), ("http://127.0.0.1:11434", "big:120b-cloud", False),
    ("https://api.example.com", "x", False), ("http://8.8.8.8", "x", False), ("https://local.example.com", "x", False),
])
def test_which_models_are_the_owners_own(address, model, own):
    assert meter.on_own_machine(address, model) is own


# ── days and periods ─────────────────────────────────────────────────────────


def test_a_day_begins_at_the_persons_midnight_and_can_have_23_hours():
    since, until = begun("day", datetime(2027, 3, 14, 4, 30, tzinfo=UTC), "America/Toronto")
    assert since.astimezone(UTC) == datetime(2027, 3, 13, 5, tzinfo=UTC)        # half past eleven in the evening there
    since, until = begun("day", datetime(2027, 3, 14, 18, tzinfo=UTC), "America/Toronto")
    assert (until.astimezone(UTC) - since.astimezone(UTC)).total_seconds() == 23 * 3600


def test_a_month_begins_on_its_first_day_there():
    since, until = begun("month", datetime(2027, 1, 31, 23, 30, tzinfo=UTC), "Asia/Tokyo")
    assert (since.date(), until.date()) == (date(2027, 2, 1), date(2027, 3, 1))


def test_the_period_before_is_as_long_as_this_one():
    week = report.span("7d", AT, "Europe/Oslo")
    assert week.since.astimezone(UTC) == datetime(2027, 1, 13, 23, tzinfo=UTC)
    assert week.until - week.since == week.before_until - week.before_since
    assert (week.since - week.before_since).days == 7
    month = report.span("month", datetime(2027, 3, 31, 12, tzinfo=UTC), "UTC")
    assert (month.before_since.date(), month.before_until.date()) == (date(2027, 2, 1), date(2027, 2, 28))


@pytest.mark.parametrize(("used", "state", "stops"), [(79, "ok", False), (80, "near", False), (99, "near", False), (100, "over", True)])
def test_a_limit_says_so_at_80_percent_and_stops_at_100(used, state, stops):
    stands = Standing(Limit("ask", "day", "tokens", 100, None, "stop"), used, AT, AT)
    assert (stands.state, stands.stops("ask"), stands.stops("reply")) == (state, stops, False)
    assert not Standing(Limit(None, "day", "tokens", 100, None, "warn"), used, AT, AT).stops("ask")


# ── nothing goes round the meter ─────────────────────────────────────────────


class Provider:
    name, url, size = "acme:big", "https://api.example.com", 3

    def stream(self, system, prompt, max_tokens=2048):
        yield "a"

    def chat(self):
        """Another way to ask the model, which nobody measures."""


def test_a_metered_provider_shows_what_it_is_and_no_way_round():
    found = meter.metered({"llm": Provider(), "asr": object()})
    assert (found["llm"].name, found["llm"].size) == ("acme:big", 3) and type(found["asr"]) is object
    with pytest.raises(AttributeError, match="not metered"):
        found["llm"].chat  # noqa: B018 - reading it is the test


def test_no_other_file_asks_a_model():
    """A model server's own addresses for an answer or an embedding stand only in the files that meter the call, and
    the providers are made in one place, where they are wrapped."""
    asks = re.compile(r"/api/(chat|generate|embed)\b|/v1/(chat/completions|messages|embeddings)|OllamaStreamingLLM\(|OllamaEmbeddingProvider\(")
    found = {p.relative_to(LOCAL).as_posix() for p in LOCAL.rglob("*.py")
             if any(asks.search(line) for line in p.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#"))}
    assert found == {"llm_adapter.py", "agents/models.py", "ask/models.py", "providers.py"}
    assert "meter.metered(select_providers(" in (LOCAL / "app.py").read_text(encoding="utf-8")


def test_a_feature_has_to_be_on_the_list_and_ends_with_its_block():
    with pytest.raises(ValueError), features.doing("a new thing"):
        pass
    with features.doing("ask"):
        assert features.current() == "ask"
    assert features.current() == "other"


def test_every_feature_on_the_list_is_named_by_somebody():
    code = "\n".join(p.read_text(encoding="utf-8") for p in LOCAL.rglob("*.py") if p.name != "features.py")
    named = set(re.findall(r"doing\(\"(\w+)\"\)|feature=\"(\w+)\"", code))
    assert {a or b for a, b in named} | {features.OTHER} == set(features.FEATURES)
