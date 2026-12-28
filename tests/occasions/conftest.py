from tests.chief_of_staff.conftest import app, clock, connect, heard  # noqa: F401 - the real engine with a clock of its own
from tests.test_tenancy import keys, tenant_engine  # noqa: F401
import pytest

from app.local import people
from tests.occasions.scene import NAME, Scene


@pytest.fixture
async def scene(app, client, clock, heard):
    await people.People.for_app(app).write(display_name=f"{NAME} Marsh", given_name=NAME)
    return Scene(app, client, clock, heard)
