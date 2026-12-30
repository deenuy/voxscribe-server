"""Connector secrets (VOX-TLS-023): what goes in never comes out, it is encrypted at rest, it belongs to one tenant,
and an engine with no safe place for it refuses. Every secret here is made up."""

import asyncio
import io
import json
import logging
import os
import subprocess
import sys
import tarfile

import httpx
import psycopg
import pytest

from app.local import connector_secrets as secret_store
from app.local import connector_secrets_catalog as catalog
from app.local import tenancy
from app.local.connector_secrets_keychain import KeychainUnavailable, MacKeychain
from tests import test_tenancy
from tests.testdb import TEST_DATABASE_URL

keys, tenant_engine = test_tenancy.keys, test_tenancy.tenant_engine   # fixtures, shared with test_tenancy

SECRET, ACCOUNT = "fake-aaaa-bbbb-cccc", "fake.person@example.test"
URL = "/v1/connectors/icloud_calendar/secret"
BODY = {"secret": SECRET, "account": ACCOUNT}


class FakeKeys:
    """A keychain in memory. `down` makes it unreachable; clearing `key` is losing it."""

    def __init__(self):
        self.key, self.down = None, None

    def load(self):
        if self.down:
            raise KeychainUnavailable(self.down)
        return self.key

    def load_or_create(self):
        if self.load() is None:
            self.key = os.urandom(32)
        return self.key


def _app(client):
    return client._transport.app


@pytest.fixture
def engine(authed_client):
    _app(authed_client).state.secret_keys = FakeKeys()
    return authed_client


async def _one(client, connector="icloud_calendar", **kw):
    listed = (await client.get("/v1/connectors", **kw)).json()
    return next(c for c in listed["connectors"] if c["id"] == connector)


async def _row(client):
    async with _app(client).state.store.pool.connection() as conn:
        return await (await conn.execute("SELECT ciphertext, nonce, key_id FROM connector_secrets")).fetchone()


def _nowhere(text: str):
    assert SECRET not in text and ACCOUNT not in text


# ── in, and never out ─────────────────────────────────────────────────────────

async def test_a_stored_secret_is_reported_as_saved_and_never_returned(engine, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    assert (await _one(engine))["state"] == "not_set_up"
    stored = await engine.put(URL, json=BODY)
    assert stored.status_code == 200 and stored.json()["state"] == "saved" and stored.json()["savedAt"].endswith("Z")
    listed = await engine.get("/v1/connectors")
    assert listed.json()["canStoreSecrets"] is True
    assert set(stored.json()) == {"id", "needs", "state", "savedAt", "reason", "ends"}
    for text in (stored.text, listed.text, caplog.text, *capfd.readouterr()):
        _nowhere(text)


async def test_the_database_holds_only_an_encrypted_form(engine):
    await engine.put(URL, json=BODY)
    sealed, _, kid = await _row(engine)
    app = _app(engine)
    assert SECRET.encode() not in bytes(sealed) and ACCOUNT.encode() not in bytes(sealed)
    assert app.state.secret_keys.key not in bytes(sealed) and kid == secret_store.key_id(app.state.secret_keys.key)
    assert await secret_store.read_secret(app, "google_maps") is None
    opened = await secret_store.read_secret(app, "icloud_calendar")
    assert (opened.secret, opened.account) == (SECRET, ACCOUNT)
    _nowhere(repr(opened))


async def test_an_export_says_that_a_secret_exists_and_holds_no_form_of_it(engine):
    await engine.put(URL, json=BODY)
    sealed, nonce, kid = await _row(engine)
    archive = await engine.get("/v1/data/export", headers={"X-Confirm": "export"})
    with tarfile.open(fileobj=io.BytesIO(archive.content)) as tar:
        rows = tar.extractfile("tables/connector_secrets.jsonl").read().decode()
    assert set(json.loads(rows)) == {"connector", "saved_at"}
    for value in (bytes(sealed).hex(), bytes(nonce).hex(), kid):
        assert value not in rows


@pytest.mark.parametrize("body", [
    {"secret": "", "account": ACCOUNT}, {"secret": "   ", "account": ACCOUNT}, {"secret": SECRET},
    {"secret": SECRET + "\n" + SECRET, "account": ACCOUNT}, {"secret": SECRET * 400, "account": ACCOUNT},
    {"secret": [SECRET], "account": ACCOUNT}, {**BODY, "extra": SECRET},
])
async def test_a_refused_secret_is_not_repeated_and_not_stored(engine, body):
    refused = await engine.put(URL, json=body)
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_request"
    _nowhere(refused.text)
    assert await _row(engine) is None


# ── replace and delete ────────────────────────────────────────────────────────

async def test_replacing_keeps_one_secret_and_deleting_leaves_none(engine):
    await engine.put(URL, json=BODY)
    first = await _row(engine)
    await engine.put(URL, json={**BODY, "secret": "fake-second"})
    app = _app(engine)
    async with app.state.store.pool.connection() as conn:
        assert (await secret_store.open_secret(conn, app.state.secret_keys, "icloud_calendar")).secret == "fake-second"
    assert (await _row(engine))[1] != first[1]          # a nonce is never used twice
    assert (await engine.delete(URL)).status_code == 204
    assert (await engine.delete(URL)).status_code == 204
    assert await _row(engine) is None and (await _one(engine))["state"] == "not_set_up"


async def test_a_failed_replace_leaves_the_earlier_secret(engine):
    await engine.put(URL, json=BODY)
    before = await _row(engine)
    _app(engine).state.secret_keys.down = "keychain_unavailable"
    assert (await engine.put(URL, json={**BODY, "secret": "fake-second"})).status_code == 503
    assert await _row(engine) == before


# ── no safe place: refuse, and say why ────────────────────────────────────────

async def test_an_unreachable_keychain_turns_entry_off_and_never_leads_to_a_new_key(engine):
    await engine.put(URL, json=BODY)
    store = _app(engine).state.secret_keys
    key, store.down = store.key, "keychain_unavailable"
    listed = (await engine.get("/v1/connectors")).json()
    assert (listed["canStoreSecrets"], listed["cannotStoreReason"]) == (False, "keychain_unavailable")
    one = await _one(engine)
    assert (one["state"], one["reason"]) == ("error", "keychain_unavailable")
    refused = await engine.put(URL, json=BODY)
    assert (refused.status_code, refused.json()["error"], refused.json()["reason"]) == (
        503, "secret_store_unavailable", "keychain_unavailable")
    store.down = None
    assert store.key == key and (await _one(engine))["state"] == "saved"


async def test_a_lost_key_is_an_error_until_the_secret_is_entered_again(engine):
    await engine.put(URL, json=BODY)
    app = _app(engine)
    app.state.secret_keys.key = None
    one = await _one(engine)
    assert (one["state"], one["reason"]) == ("error", "key_lost")
    assert app.state.secret_keys.key is None            # looking at the list made no key
    async with app.state.store.pool.connection() as conn:
        with pytest.raises(secret_store.SecretUnreadable):
            await secret_store.open_secret(conn, app.state.secret_keys, "icloud_calendar")
    assert (await engine.put(URL, json=BODY)).json()["state"] == "saved"


async def test_an_engine_with_authentication_off_stores_nothing(client):
    _app(client).state.secret_keys = FakeKeys()
    listed = (await client.get("/v1/connectors")).json()
    assert (listed["canStoreSecrets"], listed["cannotStoreReason"]) == (False, "caller_unknown")
    for refused in (await client.put(URL, json=BODY), await client.delete(URL)):
        assert refused.status_code == 503 and refused.json()["reason"] == "caller_unknown"
    assert await _row(client) is None and _app(client).state.secret_keys.key is None


async def test_no_token_no_answer(engine):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app(engine)), base_url="http://test") as stranger:
        for answer in (await stranger.get("/v1/connectors"), await stranger.put(URL, json=BODY), await stranger.delete(URL)):
            assert answer.status_code == 401


# ── which connectors ──────────────────────────────────────────────────────────

async def test_a_connector_that_is_not_offered_takes_no_secret(engine):
    for connector in catalog.CONNECTORS:
        if connector.unavailable:
            one = await _one(engine, connector.id)
            assert (one["state"], one["reason"]) == ("not_available", connector.unavailable)
            refused = await engine.put(f"/v1/connectors/{connector.id}/secret", json=BODY)
            assert refused.status_code == 409 and refused.json()["error"] == "connector_not_available"
    assert (await engine.put("/v1/connectors/nope/secret", json=BODY)).status_code == 404
    assert await _row(engine) is None


@pytest.mark.parametrize("mode", ["senior_care", "classroom"])
async def test_senior_care_and_classroom_take_no_connector_secret(engine, monkeypatch, mode):
    monkeypatch.setattr("app.local.tools.network.product_mode", lambda app: mode)
    listed = (await engine.get("/v1/connectors")).json()["connectors"]
    assert {(c["state"], c["reason"]) for c in listed} == {("not_available", "product")}
    assert (await engine.put(URL, json=BODY)).status_code == 409
    assert await _row(engine) is None


async def test_the_google_account_route_still_answers(engine):
    assert (await engine.get("/v1/connectors/google")).json()["connected"] is False


# ── whose secret ──────────────────────────────────────────────────────────────

async def test_one_persons_secret_is_neither_seen_nor_opened_by_another(tenant_engine):
    client, app, as_user = tenant_engine
    app.state.secret_keys = FakeKeys()
    ann, bob = as_user("ann"), as_user("bob")
    assert (await client.put(URL, json=BODY, headers=ann)).status_code == 200
    assert (await _one(client, headers=bob))["state"] == "not_set_up"
    assert (await client.delete(URL, headers=bob)).status_code == 204
    assert (await _one(client, headers=ann))["state"] == "saved"

    # A row copied into Bob's schema by someone with the database does not open there.
    a, b = tenancy.tenant_key("ann"), tenancy.tenant_key("bob")
    async with await psycopg.AsyncConnection.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        await conn.execute(f'INSERT INTO "{b}".connector_secrets SELECT * FROM "{a}".connector_secrets')
    with tenancy.tenant_scope(b):
        async with app.state.store.pool.connection() as conn:
            with pytest.raises(secret_store.SecretUnreadable):
                await secret_store.open_secret(conn, app.state.secret_keys, "icloud_calendar")


async def test_a_row_moved_to_another_connector_does_not_open(engine):
    await engine.put(URL, json=BODY)
    app = _app(engine)
    async with app.state.store.pool.connection() as conn:
        await conn.execute("UPDATE connector_secrets SET connector = 'google_maps'")
        with pytest.raises(secret_store.SecretUnreadable):
            await secret_store.open_secret(conn, app.state.secret_keys, "google_maps")


async def test_a_viewer_sees_states_and_changes_nothing(tenant_engine, keys):
    client, app, as_user = tenant_engine
    app.state.secret_keys = FakeKeys()
    as_user("vic")                                      # so the fixture drops this person's schema
    viewer = {"X-Identity-Token": keys.token("vic", extra={"role": "viewer"})}
    assert (await client.get("/v1/connectors", headers=viewer)).status_code == 200
    for refused in (await client.put(URL, json=BODY, headers=viewer), await client.delete(URL, headers=viewer)):
        assert (refused.status_code, refused.json()["error"]) == (403, "role_not_permitted")


async def test_erasing_a_person_removes_their_secret(tenant_engine):
    client, app, as_user = tenant_engine
    app.state.secret_keys = FakeKeys()
    ann = as_user("ann")
    await client.put(URL, json=BODY, headers=ann)
    assert (await client.delete("/v1/data", headers={**ann, "X-Confirm": "delete-all"})).status_code == 204
    assert (await _one(client, headers=ann))["state"] == "not_set_up"


# ── the real keychain tool, on a throwaway keychain file ──────────────────────

@pytest.fixture
def keychain(tmp_path):
    if sys.platform != "darwin":
        pytest.skip("the macOS keychain")
    path = str(tmp_path / "test.keychain-db")
    subprocess.run(["/usr/bin/security", "create-keychain", "-p", "test", path], check=True)
    yield path
    subprocess.run(["/usr/bin/security", "delete-keychain", path], check=False, capture_output=True)


def test_the_keychain_keeps_one_key_and_reads_it_back(keychain):
    store = MacKeychain(keychain)
    assert store.load() is None
    key = store.load_or_create()
    assert len(key) == 32 and store.load() == key and MacKeychain(keychain).load_or_create() == key


def test_two_engines_starting_together_end_with_one_key(keychain):
    async def race():
        return await asyncio.gather(*(asyncio.to_thread(MacKeychain(keychain).load_or_create) for _ in range(4)))
    assert len(set(asyncio.run(race()))) == 1


def test_a_missing_keychain_is_unreachable_and_not_an_empty_one(tmp_path):
    reason = "keychain_unavailable" if sys.platform == "darwin" else "no_keychain"
    for ask in (MacKeychain(str(tmp_path / "none.keychain-db")).load, MacKeychain(str(tmp_path / "none.keychain-db")).load_or_create):
        with pytest.raises(KeychainUnavailable) as refused:
            ask()
        assert refused.value.reason == reason


def test_the_key_is_never_in_a_process_argument(monkeypatch):
    seen = []

    def run(args, **kw):
        seen.append((args, kw.get("input")))
        code = 44 if "find-generic-password" in args else 0
        return subprocess.CompletedProcess(args, code, "", "")

    monkeypatch.setattr("app.local.connector_secrets_keychain.sys.platform", "darwin")
    monkeypatch.setattr("app.local.connector_secrets_keychain.Path.exists", lambda self: True)
    monkeypatch.setattr("app.local.connector_secrets_keychain.subprocess.run", run)
    with pytest.raises(KeychainUnavailable):            # nothing was really stored, and that is noticed
        MacKeychain("x").load_or_create()
    (args, stdin), = [s for s in seen if s[1]]
    secret = stdin.split('-w "')[1].split('"')[0]
    assert args == ["/usr/bin/security", "-i"] and not any(secret in " ".join(a) for a, _ in seen)
