"""The person's profile, and their history when sign-in is turned on later (VOX-PLT-017). Invented people."""
from __future__ import annotations

import psycopg
import pytest
from psycopg import sql

from app.local import people, tenancy
from app.local.agents.verify import verify
from scripts import adopt_history
from tests.conftest import _DB_URL
from tests.test_client_turns import engine, model, said, say  # noqa: F401 - fixture
from tests.test_tenancy import keys, tenant_engine  # noqa: F401 - fixtures

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40


@pytest.fixture
async def running(throwaway_schema):
    async with engine(throwaway_schema) as found:
        yield found


async def test_a_profile_is_empty_until_it_is_written_and_then_has_initials(running):
    _app, http = running
    empty = (await http.get("/v1/me")).json()
    assert (empty["name"], empty["initials"], empty["picture"], empty["signedIn"], empty["provider"]) == (None, None, None, False, "local")
    assert (await http.patch("/v1/me", json={"timeZone": "Europe/Oslo"})).status_code == 400         # a name comes first
    me = (await http.patch("/v1/me", json={"name": "  Ada   Lovelace Byron ", "location": {"town": "Oslo", "country": "Norway"}})).json()
    assert (me["name"], me["initials"], me["location"]) == ("Ada Lovelace Byron", "AB", {"town": "Oslo", "region": None, "country": "Norway"})
    me = (await http.patch("/v1/me", json={"email": "ada@example.test", "timeZone": "Europe/Oslo"})).json()
    assert (me["name"], me["email"], me["location"]["town"]) == ("Ada Lovelace Byron", "ada@example.test", "Oslo")    # the rest stays
    assert (await http.patch("/v1/me", json={"location": None})).json()["location"]["town"] is None


async def test_it_is_saved_with_post_and_only_what_is_sent_changes(running):
    _app, http = running
    made = await http.post("/v1/me", json={"name": "Ada Lovelace", "location": {"town": "London", "region": "Ontario", "country": "Canada"}})
    assert made.status_code == 200 and made.json()["initials"] == "AL"
    me = (await http.post("/v1/me", json={"location": {"town": "Ottawa"}})).json()
    assert me["location"] == {"town": "Ottawa", "region": "Ontario", "country": "Canada"} and me["name"] == "Ada Lovelace"
    assert (await http.get("/v1/me")).json() == me
    assert (await http.post("/v1/me", json={"name": " "})).status_code == 400


@pytest.mark.parametrize("change", [{"name": ""}, {"name": None}, {"name": "x" * 121}, {"timeZone": "Mars/Base"}, {"email": "no address"}])
async def test_what_a_profile_does_not_take(running, change):
    _app, http = running
    await http.patch("/v1/me", json={"name": "Ada"})
    assert (await http.patch("/v1/me", json=change)).status_code == 400
    assert (await http.get("/v1/me")).json()["name"] == "Ada"


@pytest.mark.parametrize(("name", "initials"), [("Ada", "A"), ("ada lovelace", "AL"), ("Ærlig Ødegård", "ÆØ"), ("- (x)", "?")])
def test_initials(name, initials):
    fields = dict.fromkeys(people.Person.__dataclass_fields__)
    assert people.Person(**{**fields, "display_name": name}).initials == initials


async def test_a_picture_is_an_image_and_nothing_else(running):
    _app, http = running
    assert (await http.put("/v1/me/picture", content=PNG)).status_code == 400                       # nobody to put it on
    await http.patch("/v1/me", json={"name": "Ada"})
    for bad in (b"", b"<svg onload=alert(1)>", b"\x89PNG\r\n\x1a\n" + b"\0" * people.MAX_PICTURE_BYTES):
        assert (await http.put("/v1/me/picture", content=bad)).status_code == 400
    me = (await http.put("/v1/me/picture", content=PNG)).json()
    got = await http.get(me["picture"])
    assert (got.content, got.headers["content-type"], got.headers["x-content-type-options"]) == (PNG, "image/png", "nosniff")
    other = (await http.put("/v1/me/picture", content=b"\xff\xd8\xff" + b"\1" * 9)).json()
    assert other["picture"] != me["picture"]
    assert (await http.delete("/v1/me/picture")).json()["picture"] is None
    assert (await http.get("/v1/me/picture")).status_code == 404


async def test_the_town_of_the_profile_is_the_one_for_the_weather(running):
    from app.local.tool_graphs import weather

    app, http = running
    await http.patch("/v1/me", json={"name": "Ada", "location": {"town": "London", "region": "Ontario", "country": "Canada"}})
    assert await weather._home(app) == "London, Ontario"


async def test_each_person_has_a_profile_of_their_own(tenant_engine):  # noqa: F811
    http, _app, as_user = tenant_engine
    ann, bob = as_user("me-ann"), as_user("me-bob")
    assert (await http.patch("/v1/me", json={"name": "Ann"}, headers=ann)).json()["signedIn"] is True
    assert (await http.put("/v1/me/picture", content=PNG, headers=ann)).status_code == 200
    assert (await http.get("/v1/me", headers=bob)).json()["name"] is None
    assert (await http.get("/v1/me/picture", headers=bob)).status_code == 404
    assert (await http.get("/v1/me")).status_code == 401


async def test_erase_takes_the_profile_with_it(running):
    _app, http = running
    await http.patch("/v1/me", json={"name": "Ada"})
    assert (await http.delete("/v1/data", headers={"X-Confirm": "delete-all"})).status_code == 204
    assert (await http.get("/v1/me")).json()["name"] is None


# ── sign-in comes later ──────────────────────────────────────────────────────


SUBJECT = "account-of-ada"


async def test_the_history_from_before_sign_in_is_there_after_it(throwaway_schema, model, tenant_engine):  # noqa: F811
    """Everything is made through the engine without sign-in, moved, and read through an engine with it."""
    signed_in, app, as_user = tenant_engine
    ada = as_user(SUBJECT)
    async with engine(throwaway_schema) as (_old, http):
        await http.patch("/v1/me", json={"name": "Ada Lovelace", "location": {"town": "Oslo"}})
        await http.put("/v1/me/picture", content=PNG)
        model.reply = ["Hello Ada."]
        first = await say(http, "how are you")
        await say(http, "Remember that my pottery class is on Tuesday", first["sessionId"])
        await say(http, "I promised Sam the drawings by Friday", first["sessionId"])
        asked = await say(http, "remind me tomorrow at eight in the morning to water the plants", first["sessionId"])
        await say(http, "yes", asked["sessionId"])
        before = (await http.get("/v1/me")).json()
        talks = [m["id"] for m in (await http.get("/v1/meetings")).json()["items"]]
    assert before["history"]["memories"] == before["history"]["reminders"] == before["history"]["commitments"] == 1

    planned = await adopt_history.adopt(_DB_URL, SUBJECT, dry_run=True, shared=throwaway_schema)
    assert (await signed_in.get("/v1/me", headers=ada)).json()["name"] is None                       # a dry run changes nothing
    done = await adopt_history.adopt(_DB_URL, SUBJECT, shared=throwaway_schema)
    assert done == {**planned, **{k: done[k] for k in done if k not in planned}} and sum(done.values()) == sum(planned.values()) > 20

    after = (await signed_in.get("/v1/me", headers=ada)).json()
    assert (after["name"], after["initials"], after["location"]["town"], after["provider"], after["signedIn"]) == (
        "Ada Lovelace", "AL", "Oslo", "google", True)
    assert after["history"] == before["history"]
    assert (await signed_in.get(after["picture"], headers=ada)).content == PNG
    assert [m["id"] for m in (await signed_in.get("/v1/meetings", headers=ada)).json()["items"]] == talks
    assert [i["content"] for i in (await signed_in.get("/v1/memory", headers=ada)).json()["items"]] == ["My pottery class is on Tuesday"]
    recalled = (await signed_in.post("/v1/voice/turns", json={"text": "when is my pottery class"}, headers=ada)).json()
    assert said(recalled) == "You told me that your pottery class is on Tuesday."                    # and it is used, and added to
    assert (await signed_in.get("/v1/me", headers=as_user("somebody-else"))).json()["history"]["memories"] == 0
    with pytest.raises(SystemExit, match="history already"):
        await adopt_history.adopt(_DB_URL, SUBJECT, shared=throwaway_schema)


async def test_a_run_and_its_journal_are_still_whole_after_the_move(throwaway_schema, throwaway_data_dir, tenant_engine):  # noqa: F811
    pytest.importorskip("langgraph")
    from tests.agents.run_fakes import engine as run_engine

    _http, app, as_user = tenant_engine
    as_user(SUBJECT)
    async with run_engine(throwaway_schema, throwaway_data_dir) as eng:
        eng.model("Lamps glow.", "Lamps glow.")
        run = await eng.ask("a line about lamps")
    await adopt_history.adopt(_DB_URL, SUBJECT, shared=throwaway_schema)
    with tenancy.tenant_scope(tenancy.tenant_key(SUBJECT)):
        assert await verify(app.state.store.pool, run.id) is None


async def test_every_table_is_moved_or_left_out_by_name(throwaway_schema):
    """A table that a later migration adds is copied without anyone thinking of it."""
    async with await psycopg.AsyncConnection.connect(_DB_URL) as conn:
        names = await adopt_history.tables(conn, throwaway_schema)
        order = await adopt_history.in_order(conn, throwaway_schema, names)
        everything = {r[0] for r in await (await conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = %s AND table_type = 'BASE TABLE'", (throwaway_schema,))).fetchall()}
        assert (await (await conn.execute(sql.SQL("SELECT count(*) FROM {}.meetings").format(sql.Identifier(throwaway_schema)))).fetchone())[0] == 0
    assert set(order) == everything - adopt_history.LEFT_OUT and {"user_profile", "memory_items", "turns", "trace_records"} <= set(order)
    assert order.index("meetings") < order.index("turns") and order.index("agent_runs") < order.index("run_journal")
