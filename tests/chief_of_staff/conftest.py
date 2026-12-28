from datetime import UTC, timedelta

import pytest

from app.local.chief_of_staff import sources
from app.local.voice import reminder_store
from tests.chief_of_staff.helpers import NOW, TZ


class Clock:
    def __init__(self) -> None:
        self.now = NOW.astimezone(UTC)

    def __call__(self):
        return self.now

    def forward(self, **delta) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def heard():
    """Every event published to the tenant: (kind, payload)."""
    return []


@pytest.fixture
async def app(client, clock, heard, monkeypatch):
    """The real engine with fake models, a clock of its own, no source connected and no voice. Its
    due-item scheduler does not run by itself."""
    from app.local import events

    app = client._transport.app
    await app.state.due_scheduler.stop()
    app.state.clock = clock
    app.state.brief_sources = {}
    app.state.started_at = clock().timestamp()
    monkeypatch.setattr(reminder_store, "device_zone", lambda _settings: str(TZ))
    publish = events.publish
    monkeypatch.setattr(events, "publish", lambda kind, data, **kw: (heard.append((kind, data)), publish(kind, data, **kw))[1])
    return app


@pytest.fixture
def connect(app):
    """connect(calendar=[...], mail=[...]) or connect(calendar=None) for one that fails."""
    def connect(**given):
        for name, items in given.items():
            async def read(_app, _window, items=items):
                if items is None:
                    raise ConnectionError
                return sources.Reading(sources.OK, tuple(items))
            app.state.brief_sources[name] = read
    return connect
