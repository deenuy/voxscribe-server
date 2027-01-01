"""The gate itself. See the package."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import httpx

from app.local.egress.book import FAILED, STOPPED, Book, Row
from app.local.egress.words import address, at_home, clean, sent

log = logging.getLogger("app.local.egress")

WEB_SEARCH, PAGE, BOARD, MAPS, MAP, WEATHER, FILMS, NEWS, PHONE, CONNECTOR, GOOGLE, VIDEO, KEYS, MODEL, TRACES = (
    "web_search", "page", "job_board", "google_maps", "openstreetmap", "weather", "films", "news", "phone", "connector", "google_account", "video", "sign_in_keys", "model", "traces")

NOT_RECORDED = "not_recorded"
# What the person hears or reads then, whatever it was that had to go out. At once, and the conversation goes on.
LINE = "I can't look that up right now, because I can't keep a record of it."


class NotRecorded(httpx.ConnectError):
    """The row could not be written, so nothing was sent. For a caller it is a service that cannot be reached."""

    code = NOT_RECORDED


_book: Book | None = None


def use(app) -> Book | None:
    """Where the rows go, from the start of the engine or the worker. None: switched off, and everything goes as it did before."""
    global _book
    _book = Book(app) if app is not None else None
    return _book


def book() -> Book | None:
    return _book


async def settle() -> None:
    """How the last calls ended is written, if anything writes it."""
    if _book is not None:
        await _book.settle()


@asynccontextmanager
async def going_out(kind: str, *, to: str, text: str, at: str = "", method: str = "", secrets: Sequence[str] = ()) -> AsyncIterator[Row]:
    """Around the call. Raises NotRecorded before it when there is no row. Whoever makes the call may put `status` and `error` on the row."""
    row, kept = Row(kind, to, clean(text, secrets), method, at), _book
    if kept is None:
        yield row
        return
    try:
        await kept.before(row)
    except Exception as exc:  # noqa: BLE001 - whatever it was, there is no row
        log.error("egress: not written down, so not sent kind=%s error=%s", kind, type(exc).__name__)
        raise NotRecorded("not written down, so not sent") from None
    try:
        yield row
    except BaseException as exc:
        row.outcome, row.error = (STOPPED, None) if isinstance(exc, (asyncio.CancelledError, GeneratorExit)) else (FAILED, row.error or type(exc).__name__)
        raise
    finally:
        kept.after(row)


class _Recorded(httpx.AsyncBaseTransport):
    """Each request on the way out, also one that a redirect made."""

    def __init__(self, kind: str, inner: httpx.AsyncBaseTransport, to: str, secrets: Sequence[str]) -> None:
        self._kind, self._inner, self._to, self._secrets = kind, inner, to, tuple(secrets)

    async def __aenter__(self) -> _Recorded:
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._inner.__aexit__(*exc)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if not self._to and at_home(request.url.host):
            return await self._inner.handle_async_request(request)
        url, body = str(request.url), await request.aread()
        said = sent(url, body, request.headers.get("content-type", "").partition(";")[0].strip().lower(), self._secrets)
        async with going_out(self._kind, to=self._to or request.url.host, text=said, at=address(url, self._secrets), method=request.method, secrets=self._secrets) as row:
            answer = await self._inner.handle_async_request(request)
            row.status = answer.status_code
            return answer


def client(kind: str, *, transport: httpx.AsyncBaseTransport | None = None, to: str = "", secrets: Sequence[str] = (), **options: Any) -> httpx.AsyncClient:
    """An httpx client for a way out. `to`: who gets it in the end, when what is asked is beside the engine and passes it on; then a request to
    this machine counts as well. `secrets`: what has to stay out of the book wherever it stands. A header is never written down."""
    if _book is None:
        return httpx.AsyncClient(**({} if transport is None else {"transport": transport}), **options)
    return httpx.AsyncClient(transport=_Recorded(kind, transport or httpx.AsyncHTTPTransport(), to, secrets), **options)
