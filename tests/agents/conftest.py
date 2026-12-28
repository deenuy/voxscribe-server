import pytest

from app.local.agents.store import AgentStore
from app.local.store import Store
from tests.agents.helpers import Clock
from tests.conftest import _DB_URL


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def published():
    return []


@pytest.fixture
async def db(throwaway_schema):
    store = await Store.create(_DB_URL, schema=throwaway_schema, enforced=False)
    yield store
    await store.close()


@pytest.fixture
def store(db, clock, published):
    return AgentStore(db.pool, clock=clock, publish=lambda kind, data: published.append((kind, data)))


@pytest.fixture
async def eng(throwaway_schema, throwaway_data_dir):
    """An engine that executes runs (tests/agents/run_fakes.py)."""
    pytest.importorskip("langgraph")
    from tests.agents.run_fakes import engine

    async with engine(throwaway_schema, throwaway_data_dir) as made:
        yield made


@pytest.fixture
def published_events(monkeypatch):
    """Every event an agent store sends, as (kind, data)."""
    seen = []
    monkeypatch.setitem(AgentStore.__init__.__kwdefaults__, "publish", lambda kind, data: seen.append((kind, data)))
    return seen


@pytest.fixture
def library(monkeypatch):
    """A pretend library connector (tests/connectors/library_service.py); `library.attach(app)` uses it."""
    pytest.importorskip("mcp")
    from app.local.connectors import executor
    from tests.connectors.library_service import LibraryService, approved_connectors

    monkeypatch.setattr(executor, "_SERVED", {t.name: (c, t) for c in approved_connectors() for t in c.tools})
    with LibraryService() as service:
        yield service
