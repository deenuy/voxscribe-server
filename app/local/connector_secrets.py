"""Stores a connector's secret, encrypted, in the tenant's schema (VOX-TLS-023).

AES-256-GCM. The tenant and the connector are authenticated with the ciphertext, so a row copied to another tenant's
schema, or renamed to another connector, does not open there. The connection comes from the tenant pool, which is what
decides whose schema a row is in.

For the rest of the engine, inside the scope of the tenant it works for:

  await read_secret(app, "icloud_calendar")      the credential, to call the provider with, or None when none is stored
  await connector_state(app, "icloud_calendar")  whether it is set up, and why not

Nothing else here logs, raises or returns a secret. Never give what read_secret returns to a route, an event, a log
line, a model or a trace.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel

from app.local import connector_secrets_catalog as catalog
from app.local import tenancy
from app.local.connector_secrets_keychain import KeychainUnavailable, KeyStore
from app.local.timefmt import iso_z
from app.local.tools import network

_NONCE_BYTES = 12
_SHARED = "shared"      # the single scope with isolation off; never a tenant key, those start with t_


class SecretUnreadable(Exception):
    """A stored secret cannot be opened: its key is gone, or the row does not belong here."""


@dataclass(frozen=True)
class StoredSecret:
    key_id: str
    saved_at: datetime


@dataclass(frozen=True)
class Credential:
    secret: str = field(repr=False)
    account: str | None = field(default=None, repr=False)


def key_id(key: bytes) -> str:
    """Names a key without revealing it."""
    return hashlib.sha256(b"voxscribe-connector-key:" + key).hexdigest()[:16]


def _bound_to(connector: str, kid: str) -> bytes:
    return json.dumps(["connector-secret", 1, tenancy.current_tenant() or _SHARED, connector, kid]).encode()


async def stored(conn) -> dict[str, StoredSecret]:
    """Which connectors have a secret. Reads no ciphertext."""
    cur = await conn.execute("SELECT connector, key_id, saved_at FROM connector_secrets")
    return {name: StoredSecret(kid, saved_at) for name, kid, saved_at in await cur.fetchall()}


async def put(conn, keys: KeyStore, connector: str, credential: Credential) -> StoredSecret:
    """Store or replace a secret. The earlier one stays until this one is written. Raises KeychainUnavailable."""
    key = await asyncio.to_thread(keys.load_or_create)
    kid, nonce = key_id(key), os.urandom(_NONCE_BYTES)
    plain = json.dumps({"secret": credential.secret, "account": credential.account}).encode()
    sealed = AESGCM(key).encrypt(nonce, plain, _bound_to(connector, kid))
    cur = await conn.execute(
        """
        INSERT INTO connector_secrets (connector, tenant, ciphertext, nonce, key_id, saved_at)
        VALUES (%s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
        ON CONFLICT (connector) DO UPDATE SET tenant = EXCLUDED.tenant, ciphertext = EXCLUDED.ciphertext, nonce = EXCLUDED.nonce,
            key_id = EXCLUDED.key_id, saved_at = EXCLUDED.saved_at
        RETURNING saved_at
        """,
        (connector, tenancy.current_tenant(), sealed, nonce, kid),
    )
    return StoredSecret(kid, (await cur.fetchone())[0])


async def delete(conn, connector: str) -> None:
    await conn.execute("DELETE FROM connector_secrets WHERE connector = %s", (connector,))


async def open_secret(conn, keys: KeyStore, connector: str) -> Credential | None:
    """The secret itself; None when none is stored. Raises SecretUnreadable or KeychainUnavailable."""
    cur = await conn.execute("SELECT ciphertext, nonce, key_id FROM connector_secrets WHERE connector = %s", (connector,))
    row = await cur.fetchone()
    if row is None:
        return None
    sealed, nonce, kid = bytes(row[0]), bytes(row[1]), row[2]
    key = await asyncio.to_thread(keys.load)
    if key is None or key_id(key) != kid:
        raise SecretUnreadable("the key that encrypted this secret is gone")
    try:
        plain = AESGCM(key).decrypt(nonce, sealed, _bound_to(connector, kid))
    except InvalidTag:
        raise SecretUnreadable("this secret was not stored here") from None
    data = json.loads(plain)
    return Credential(secret=data["secret"], account=data["account"])


class ConnectorState(BaseModel):
    id: str
    needs: Literal["account_and_password", "api_key", "consent"]
    state: Literal["not_available", "not_set_up", "saved", "error"]
    savedAt: str | None = None
    # Why it is not available: product, not_confirmed, no_provider, no_key.
    # Why it is in error: key_lost (enter the secret again), keychain_unavailable, no_keychain, key_unreadable.
    reason: str | None = None
    # The first and the last four characters of a long key, for the few connectors whose catalog entry says so. Never more of it.
    ends: list[str] | None = None


LONG = 24                       # of a shorter one, eight characters would give too much away


def ends_of(secret: str) -> list[str] | None:
    return [secret[:4], secret[-4:]] if len(secret) >= LONG else None


async def _ends(app, conn, connector: catalog.Connector) -> list[str] | None:
    try:
        held = await open_secret(conn, app.state.secret_keys, connector.id)
    except (SecretUnreadable, KeychainUnavailable):
        return None
    return ends_of(held.secret) if held is not None else None


def unavailable_reason(app, connector: catalog.Connector) -> str | None:
    if network.product_mode(app) in network.RESTRICTED_MODES or not network.profile_network_allowed(app):
        return catalog.PRODUCT
    return connector.unavailable


async def connector_states(app) -> tuple[list[ConnectorState], str | None]:
    """Every connector's state, and why the key cannot be reached (None when it can)."""
    async with app.state.store.pool.connection() as conn:
        saved = await stored(conn)
        ends = {c.id: await _ends(app, conn, c) for c in catalog.CONNECTORS if c.shows_ends and c.id in saved}
    current, problem = None, None
    try:
        key = await asyncio.to_thread(app.state.secret_keys.load)
        current = key_id(key) if key else None
    except KeychainUnavailable as exc:
        problem = exc.reason

    def state(c: catalog.Connector) -> ConnectorState:
        if reason := unavailable_reason(app, c):
            return ConnectorState(id=c.id, needs=c.needs, state="not_available", reason=reason)
        row = saved.get(c.id)
        if row is None:
            return ConnectorState(id=c.id, needs=c.needs, state="not_set_up")
        wrong = problem or (None if row.key_id == current else "key_lost")
        return ConnectorState(id=c.id, needs=c.needs, state="error" if wrong else "saved",
                              savedAt=iso_z(row.saved_at), reason=wrong, ends=None if wrong else ends.get(c.id))

    return [state(c) for c in catalog.CONNECTORS], problem


async def connector_state(app, connector: str) -> ConnectorState:
    """One connector's state for the tenant in scope. KeyError when there is no such connector."""
    states, _ = await connector_states(app)
    return {s.id: s for s in states}[connector]


async def read_secret(app, connector: str) -> Credential | None:
    """The credential for the engine's own call to the provider, for the tenant in scope; None when none is stored.
    Raises SecretUnreadable (it has to be entered again) or KeychainUnavailable (it cannot be read now)."""
    async with app.state.store.pool.connection() as conn:
        return await open_secret(conn, app.state.secret_keys, connector)
