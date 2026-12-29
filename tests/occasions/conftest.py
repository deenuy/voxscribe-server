from tests.chief_of_staff.conftest import app, clock, connect, heard  # noqa: F401 - the real engine with a clock of its own
from tests.test_tenancy import keys, tenant_engine  # noqa: F401
import pytest

from app.local import people
from tests.occasions.scene import NAME, Scene


@pytest.fixture(autouse=True)
def one_zone(monkeypatch):
    """The times that are said and the quiet hours are of this zone, wherever the tests run."""
    monkeypatch.setenv("TZ", "America/Toronto")


@pytest.fixture
async def scene(app, client, clock, heard):
    await people.People.for_app(app).write(display_name=f"{NAME} Marsh", given_name=NAME)
    return Scene(app, client, clock, heard)
