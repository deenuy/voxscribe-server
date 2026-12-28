"""GET /v1/usage and its companions: the figures, the pages, the limits and the file."""
from __future__ import annotations

import csv
import io
import tarfile
from datetime import UTC, datetime, timedelta

import pytest

from tests.usage.test_ledger import row

NOON = datetime(2027, 1, 20, 17, tzinfo=UTC)                # noon in Toronto


@pytest.fixture
async def http(running):
    app, client = running
    app.state.clock = lambda: NOON
    await client.patch("/v1/me", json={"name": "Ada", "timeZone": "America/Toronto"})
    yield client


@pytest.fixture
def keep(running, http):
    app, _ = running

    async def rows(*made) -> None:
        for r in made:
            app.state.usage.add(r)
        await app.state.usage.flush()
    return rows


def ago(**delta) -> datetime:
    return NOON - timedelta(**delta)


async def test_the_figures_of_a_week_and_the_change_against_the_one_before(http, keep):
    await keep(row(at=ago(hours=1), tokens_in=300, tokens_out=100, duration_ms=2000),
               row(at=ago(days=1), tokens_in=100, estimated=True, feature="summary", duration_ms=4000, tokens_out=0),
               row(at=ago(hours=2), kind="embedding", feature="memory", model="nomic-embed-text", tokens_in=100, tokens_out=0, duration_ms=10),
               row(at=ago(days=2), status="failed", error_code="timed_out", tokens_in=0, tokens_out=0, duration_ms=1000),
               row(at=ago(days=8), tokens_in=200, tokens_out=100, duration_ms=1000), row(at=ago(days=20)))
    seen = (await http.get("/v1/usage?period=7d")).json()
    totals = seen["totals"]
    assert (totals["calls"], totals["failed"], totals["tokensIn"], totals["tokensOut"]) == (4, 1, 500, 100)
    assert (totals["estimatedShare"], totals["modelSeconds"], totals["ownMachineSeconds"]) == (round(100 / 600, 4), 7.0, 7.0)
    assert (totals["typicalMs"], totals["costMicros"], totals["unpricedCalls"]) == (3000, 0, 0)      # written answers only
    assert seen["before"]["calls"] == 1 and seen["change"] == {"tokens": 100.0, "calls": 300.0, "modelSeconds": 600.0, "cost": None}
    assert [f["feature"] for f in seen["byFeature"]] == ["reply", "memory", "summary"]
    assert {m["model"]: m["kind"] for m in seen["byModel"]} == {"gemma4:12b": "chat", "nomic-embed-text": "embedding"}
    assert seen["failures"] == [{"code": "timed_out", "calls": 1}] and (seen["state"], seen["dropped"]) == ("on", 0)


async def test_days_are_cut_in_the_persons_time_zone_and_an_empty_one_is_there(http, keep):
    late = datetime(2027, 1, 20, 4, 30, tzinfo=UTC)         # half past eleven in the evening of the 19th in Toronto
    await keep(row(at=late, tokens_in=1, tokens_out=0), row(at=late + timedelta(hours=1), tokens_in=2, tokens_out=0))
    seen = (await http.get("/v1/usage?period=7d")).json()
    days = {d["day"]: d["tokensIn"] for d in seen["byDay"]}
    assert seen["timeZone"] == "America/Toronto" and len(days) == 7
    assert (days["2027-01-18"], days["2027-01-19"], days["2027-01-20"]) == (0, 1, 2)
    await http.patch("/v1/me", json={"timeZone": "Asia/Tokyo"})
    assert {d["day"]: d["tokensIn"] for d in (await http.get("/v1/usage?period=7d")).json()["byDay"]}["2027-01-20"] == 3


async def test_a_limit_for_a_day_starts_again_at_the_persons_midnight(http, keep):
    await keep(row(at=datetime(2027, 1, 20, 4, 30, tzinfo=UTC), tokens_in=100, tokens_out=0), row(at=ago(hours=1), tokens_in=85, tokens_out=0))
    res = await http.put("/v1/usage/limits", json={"limits": [{"period": "day", "measure": "tokens", "amount": 100},
                                                              {"period": "month", "measure": "tokens", "amount": 1000}]})
    day, month = res.json()["limits"]
    assert (day["used"], day["state"], day["share"], month["used"], month["state"]) == (85, "near", 0.85, 185, "ok")
    assert datetime.fromisoformat(day["until"]) == datetime(2027, 1, 21, 5, tzinfo=UTC)
    assert (await http.get("/v1/usage")).json()["limits"] == [day, month]


async def test_a_price_that_is_not_known_is_never_shown_as_nothing(http, keep):
    outside = dict(at=ago(hours=1), own_machine=False, provider="acme", model="big")
    await keep(row(**outside, cost_micros=None, rate_version=None))
    seen = (await http.get("/v1/usage")).json()
    assert (seen["totals"]["costMicros"], seen["totals"]["unpricedCalls"]) == (None, 1)
    await keep(row(**outside, cost_micros=2500, currency="USD", rate_version="2027-01"), row(**outside, cost_micros=9, currency="EUR"))
    [model] = (await http.get("/v1/usage")).json()["byModel"]
    assert (model["costMicros"], model["currency"], model["unpricedCalls"]) == (2500, "USD", 2)  # euros are not dollars


@pytest.mark.parametrize("period", ["24h", "30d", "month"])
async def test_an_empty_ledger_has_figures_of_nothing(http, period):
    seen = (await http.get(f"/v1/usage?period={period}")).json()
    assert (seen["totals"]["calls"], seen["totals"]["typicalMs"], seen["totals"]["costMicros"]) == (0, None, 0)
    assert set(seen["change"].values()) == {None} and seen["byFeature"] == seen["limits"] == []
    assert len(seen["byDay"]) == {"24h": 2, "30d": 30, "month": 20}[period]


async def test_the_newest_calls_come_page_by_page(http, keep):
    await keep(*(row(at=ago(minutes=n), tokens_in=n, feature="ask" if n % 2 else "reply") for n in range(1, 6)))
    first = (await http.get("/v1/usage/calls?limit=2")).json()
    second = (await http.get(f"/v1/usage/calls?limit=2&cursor={first['nextCursor']}")).json()
    third = (await http.get(f"/v1/usage/calls?limit=2&cursor={second['nextCursor']}")).json()
    assert [c["tokensIn"] for page in (first, second, third) for c in page["calls"]] == [1, 2, 3, 4, 5]
    assert third["nextCursor"] is None and first["calls"][0]["label"] == "Questions about your recordings and documents"
    assert [c["tokensIn"] for c in (await http.get("/v1/usage/calls?feature=reply")).json()["calls"]] == [2, 4]
    for bad in ("cursor=x", "limit=0", "status=fine"):
        assert (await http.get(f"/v1/usage/calls?{bad}")).status_code == 400


@pytest.mark.parametrize("wrong", [
    {"amount": 0}, {"amount": -5}, {"amount": 2**60}, {"period": "week"}, {"measure": "calls"}, {"onReach": "explode"},
    {"feature": "nothing we know"}, {"amount": "many"}])
async def test_a_limit_that_makes_no_sense_is_refused_and_the_old_ones_stay(http, wrong):
    good = {"period": "day", "measure": "tokens", "amount": 100}
    assert (await http.put("/v1/usage/limits", json={"limits": [good]})).status_code == 200
    assert (await http.put("/v1/usage/limits", json={"limits": [{**good, **wrong}]})).status_code == 400
    assert (await http.put("/v1/usage/limits", json={"limits": [good, good]})).status_code == 400
    assert [x["amount"] for x in (await http.get("/v1/usage/limits")).json()["limits"]] == [100]


async def test_the_file_has_every_call_and_every_day_also_the_days_whose_calls_are_gone(running, http, keep):
    app, _ = running
    await keep(row(at=ago(hours=1), tokens_in=5), row(at=ago(hours=2), tokens_in=6), row(at=ago(days=10), tokens_in=7),
               row(at=datetime(2027, 1, 20, 4, 30, tzinfo=UTC), tokens_in=8))      # the evening before, in Toronto
    async with app.state.store.pool.connection() as conn:
        await conn.execute("INSERT INTO ai_usage_days (day, provider, model, feature, kind, own_machine, calls, failed, stopped, refused,"
                           " estimated_calls, unpriced_calls, tokens_in, tokens_out, tokens_cached, duration_ms, cost_micros)"
                           " VALUES ('2026-06-01', 'ollama', 'old', 'reply', 'chat', true, 9, 0, 0, 0, 0, 0, 900, 9, 0, 1, 0)")

    async def read(query: str) -> list[dict]:
        res = await http.get(f"/v1/usage/export?{query}")
        assert res.headers["content-type"].startswith("text/csv") and "attachment" in res.headers["content-disposition"]
        return list(csv.DictReader(io.StringIO(res.text)))

    assert [r["tokens_in"] for r in await read("rows=calls")] == ["7", "8", "6", "5"]
    assert [(r["day"], r["calls"], r["tokens_in"]) for r in await read("rows=days")] == [
        ("2026-06-01", "9", "900"), ("2027-01-10", "1", "7"), ("2027-01-19", "1", "8"), ("2027-01-20", "2", "11")]
    assert len(await read("rows=days&period=7d")) == 2 and "tenant" not in (await read("rows=calls"))[0]


async def test_the_copy_of_everything_has_the_ledger_and_the_limits(http, keep):
    await keep(row(at=ago(hours=1)))
    await http.put("/v1/usage/limits", json={"limits": [{"period": "day", "measure": "tokens", "amount": 100}]})
    archive = await http.get("/v1/data/export", headers={"X-Confirm": "export"})
    with tarfile.open(fileobj=io.BytesIO(archive.content)) as tar:
        assert {"tables/ai_usage.jsonl", "tables/ai_usage_days.jsonl", "tables/ai_usage_limits.jsonl"} <= set(tar.getnames())


async def test_health_says_whether_calls_are_recorded(http):
    assert (await http.get("/v1/health")).json()["usage"] == {"state": "ok", "dropped": 0}
