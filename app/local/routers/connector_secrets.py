"""Connector states and secrets (VOX-TLS-023): list, store or replace, delete.

A stored secret goes in and never comes out: no answer, error, event or log line here carries one, or the account name
stored with it.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field, SecretStr

from app.local import connector_secrets as store
from app.local import connector_secrets_catalog as catalog
from app.local.connector_secrets import ConnectorState
from app.local.connector_secrets_keychain import KeychainUnavailable
from app.local.errors import EngineError, InvalidRequestError, NotFoundError
from app.local.identity import require_secret_change

router = APIRouter(prefix="/v1/connectors", tags=["connectors"])
log = logging.getLogger(__name__)

NO_CALLER = "caller_unknown"


class ConnectorList(BaseModel):
    canStoreSecrets: bool
    # Why not: caller_unknown, no_keychain, keychain_unavailable, key_unreadable.
    cannotStoreReason: str | None = None
    connectors: list[ConnectorState]


class ConnectorSecret(BaseModel):
    model_config = {"extra": "forbid"}

    secret: SecretStr = Field(max_length=4096)
    account: SecretStr | None = Field(default=None, max_length=320)


class SecretStoreUnavailable(EngineError):
    def __init__(self, reason: str):
        super().__init__("secret_store_unavailable", "this engine cannot keep a secret safely now", 503,
                         {"reason": reason})


def _caller_unknown(request: Request) -> bool:
    """An engine started with authentication off answers any program on the machine: it does not know who is asking."""
    return request.app.state.auth_disabled and getattr(request.state, "identity", None) is None


def _may_change(request: Request) -> None:
    if _caller_unknown(request):
        raise SecretStoreUnavailable(NO_CALLER)
    require_secret_change(getattr(request.state, "identity", None))


@router.get("", response_model=ConnectorList)
async def list_connectors(request: Request) -> ConnectorList:
    """Every connector with its state, and whether this engine can keep a secret. Never a secret."""
    states, problem = await store.connector_states(request.app)
    cannot = NO_CALLER if _caller_unknown(request) else problem
    return ConnectorList(canStoreSecrets=cannot is None, cannotStoreReason=cannot, connectors=states)


@router.put("/{connector_id}/secret", response_model=ConnectorState)
async def put_connector_secret(request: Request, connector_id: str, body: ConnectorSecret) -> ConnectorState:
    """Store or replace a connector's secret, encrypted. The answer holds the state only."""
    connector = _known(connector_id)
    _may_change(request)
    if store.unavailable_reason(request.app, connector) or connector.needs == "consent":
        raise EngineError("connector_not_available", "this connector cannot be set up on this engine", 409)
    secret = _clean(body.secret, "secret")
    account = _clean(body.account, "account") if body.account else None
    if connector.needs == "account_and_password" and account is None:
        raise InvalidRequestError("account: this connector needs an account name")
    try:
        async with request.app.state.store.pool.connection() as conn:
            await store.put(conn, request.app.state.secret_keys, connector.id,
                            store.Credential(secret=secret, account=account))
    except KeychainUnavailable as exc:
        raise SecretStoreUnavailable(exc.reason) from None
    log.info("connector secrets: stored connector=%s", connector.id)
    return await store.connector_state(request.app, connector.id)


@router.delete("/{connector_id}/secret", status_code=204)
async def delete_connector_secret(request: Request, connector_id: str) -> Response:
    """Delete a connector's secret. Safe to repeat, and works when the keychain does not."""
    connector = _known(connector_id)
    _may_change(request)
    async with request.app.state.store.pool.connection() as conn:
        await store.delete(conn, connector.id)
    log.info("connector secrets: deleted connector=%s", connector.id)
    return Response(status_code=204)


def _known(connector_id: str) -> catalog.Connector:
    connector = catalog.find(connector_id)
    if connector is None:
        raise NotFoundError("no such connector")
    return connector


def _clean(value: SecretStr, name: str) -> str:
    """The value without the spaces a paste brings along. An error names the field, never what was in it."""
    text = value.get_secret_value().strip()
    if not text or not text.isprintable():
        raise InvalidRequestError(f"{name}: must be text on one line and not empty")
    return text
