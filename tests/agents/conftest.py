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
