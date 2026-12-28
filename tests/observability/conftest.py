from __future__ import annotations

import pytest

from app.local.observability import tracer
from tests.conftest import make_app


@pytest.fixture
async def app(throwaway_schema):
    """The app with its store and tracer, and nothing running on its own."""
    made = await make_app(throwaway_schema)
    yield made
    await made.state.store.close()


@pytest.fixture
def pool(app):
    return app.state.store.pool


@pytest.fixture
def tell(app):
    """tell(n): n spans of one turn, written."""
    async def spans(n: int = 1, trace: str = "a" * 32, **span) -> None:
        for _ in range(n):
            app.state.tracer.emit(trace=trace, kind="gate", **span)
        await app.state.tracer.flush()

    assert isinstance(app.state.tracer, tracer.Tracer)
    return spans
