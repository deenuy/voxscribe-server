from __future__ import annotations

import pytest

from app.local import connector_secrets as secrets
from app.local.observability import sending, tracer
from tests.conftest import make_app
from tests.observability.fake_langfuse import ACCOUNT, SECRET, FakeLangfuse
from tests.test_connector_secrets import FakeKeys


@pytest.fixture
def langfuse(monkeypatch):
    fake = FakeLangfuse()
    monkeypatch.setattr(sending.Langfuse, "transport", fake)
    return fake


@pytest.fixture
async def app(throwaway_schema, langfuse):
    """The app with its store and tracer, and nothing running on its own."""
    made = await make_app(throwaway_schema)
    made.state.secret_keys = FakeKeys()
    yield made
    await made.state.store.close()


@pytest.fixture
def pool(app):
    return app.state.store.pool


@pytest.fixture
def viewer(app, monkeypatch):
    """The sender. The viewer has had time to take in what it was given, and every look is a new one."""
    monkeypatch.setattr(sending, "SETTLE_S", 0.0)
    monkeypatch.setattr(sending, "LOOK_AGAIN_S", 0.0)
    return app.state.trace_viewer


@pytest.fixture
async def key(app, pool):
    async def store(secret: str = SECRET) -> None:
        async with pool.connection() as conn:
            await secrets.put(conn, app.state.secret_keys, sending.CONNECTOR, secrets.Credential(secret, ACCOUNT))
            await conn.commit()

    await store()
    return store


@pytest.fixture
def tell(app):
    """tell(n): n spans of one turn, written."""
    async def spans(n: int = 1, trace: str = "a" * 32, **span) -> None:
        for _ in range(n):
            app.state.tracer.emit(trace=trace, kind="gate", **span)
        await app.state.tracer.flush()

    assert isinstance(app.state.tracer, tracer.Tracer)
    return spans
