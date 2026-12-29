"""WS /v1/dictation: say something into a field (app/local/dictation.py).

    in    binary    16-bit mono sound at 16 kHz, at most a second in a frame
          text      {"type": "stop"}      write down what was said and end
                    {"type": "cancel"}    throw it away. Closing the connection does the same
    out   {"type": "ready", "loaded"}     `loaded` false: the recognizer is read from disk first, which takes some seconds
          {"type": "words", "text"}       all words so far; the last ones may still change
          {"type": "done", "reason", "text"}
                                          stopped, silence, nothing, time, conversation, replaced. Then it closes
          {"type": "error", "code"}       conversation_open, mode_not_allowed, role_not_permitted, provider_unavailable,
                                          invalid_audio. Then it closes

Who is calling is told as on the live socket: a ticket of POST /v1/tickets for this path, or headers. For the personal and
the IdeaScribe product.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.local import dictation as d
from app.local import tenancy
from app.local.identity import (
    DEVICE_CONTROL_ROLES,
    AccessDenied,
    Identity,
    IdentityError,
    caller_for,
)
from app.local.routers.ask import MODES
from app.local.tools.network import product_mode

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["dictation"])

_NO_SOUND_S = 5.0               # the connection is there and nothing comes: the microphone went away
_WAITING_BYTES = (d.LIMIT_MS // 1000 + 5) * d.BYTES_PER_S       # what may wait while the recognizer is loaded


class _Refused(Exception):
    pass


async def _caller(ws: WebSocket, ticket: str | None, token: str | None) -> tuple[str | None, Identity | None]:
    """(tenant, identity); both None with isolation off. Raises _Refused."""
    app = ws.app
    enforced = getattr(app.state, "identity", None) is not None
    if ticket is not None:
        grant = app.state.tickets.redeem(ticket, ws.url.path)
        if grant is None or enforced and grant.tenant is None:
            raise _Refused("ticket_invalid")
        return grant.tenant, grant.identity
    if not app.state.auth_disabled:
        said = ws.headers.get("authorization", "")
        given = said[7:] if said.startswith("Bearer ") else None if enforced else token
        if not given or not hmac.compare_digest(given.encode(), app.state.auth_token.encode()):
            raise _Refused("invalid token")
    if not enforced:
        return None, None
    try:
        identity = await caller_for(app, ws.headers.get("x-identity-token"))
    except IdentityError:
        raise _Refused("identity required") from None
    except AccessDenied as exc:
        raise _Refused(exc.code) from None
    return tenancy.tenant_key(identity.subject), identity


@router.websocket("/dictation")
async def dictate(ws: WebSocket, ticket: str | None = None, token: str | None = None) -> None:
    try:
        tenant, identity = await _caller(ws, ticket, token)
    except _Refused as why:
        await ws.close(code=1008, reason=str(why))
        return
    app = ws.app
    await ws.accept()
    asr = app.state.providers.get("asr")
    refused = ("mode_not_allowed" if product_mode(app) not in MODES else
               "role_not_permitted" if identity is not None and identity.role not in DEVICE_CONTROL_ROLES else
               "provider_unavailable" if asr is None else
               "conversation_open" if d.in_conversation(app, tenant) else None)
    if refused:
        await _last(ws, {"type": "error", "code": refused})
        return
    book, mine = d.Dictations.of(app), None
    try:
        with tenancy.tenant_scope(tenant) if tenant else contextlib.nullcontext():
            mine = book.begin(tenant)
            d.set_wake_aside(app, tenant, d.LIMIT_MS / 1000 + 5)
            await _listen(ws, asr, lambda: d.REPLACED if not book.current(tenant, mine) else d.CONVERSATION if d.in_conversation(app, tenant) else None)
    except (WebSocketDisconnect, RuntimeError):     # the page is gone: there is nobody to give the words to
        pass
    finally:
        if book.current(tenant, mine):
            book.end(tenant, mine)
            d.set_wake_aside(app, tenant, 0)


async def _last(ws: WebSocket, message: dict) -> None:
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        await ws.send_json(message)
        await ws.close()


async def _receive(ws: WebSocket, sound: asyncio.Queue) -> None:
    """Puts what arrives in the queue: bytes, then None for "stop", or a code. Ends with the connection."""
    waiting = 0
    while True:
        message = await ws.receive()
        if message["type"] == "websocket.disconnect":
            _throw_away(sound)
            return
        if (pcm := message.get("bytes")) is not None:
            waiting += len(pcm)
            if not pcm or len(pcm) % 2 or len(pcm) > d.BYTES_PER_S:
                sound.put_nowait("invalid_audio")
                return
            if waiting <= _WAITING_BYTES:           # all that one dictation can use
                sound.put_nowait(pcm)
            continue
        try:
            kind = json.loads(message.get("text") or "").get("type")
        except (ValueError, AttributeError):
            continue
        if kind == "stop":
            sound.put_nowait(None)
        elif kind == "cancel":
            _throw_away(sound)
            return


def _throw_away(sound: asyncio.Queue) -> None:
    """What still waits is not listened to any more."""
    while not sound.empty():
        sound.get_nowait()
    sound.put_nowait("gone")


async def _listen(ws: WebSocket, asr, interrupted) -> None:
    said, sound, sent = d.Dictation(asr, ws.app.state.settings), asyncio.Queue(), ""
    receiver = asyncio.create_task(_receive(ws, sound))
    reason = None
    try:
        await ws.send_json({"type": "ready", "loaded": bool(getattr(asr, "loaded", True))})
        while reason is None:
            try:
                piece = await asyncio.wait_for(sound.get(), _NO_SOUND_S)
            except TimeoutError:
                reason = d.STOPPED
                break
            if piece == "gone":
                reason = "cancelled"
                return
            if isinstance(piece, str):
                reason = piece
                await _last(ws, {"type": "error", "code": piece})
                return
            if (reason := interrupted()) or piece is None:
                reason = reason or d.STOPPED
                break
            reason = await asyncio.to_thread(said.push, piece)
            if said.text != sent and reason is None:
                sent = said.text
                await ws.send_json({"type": "words", "text": sent})
        # The person may already have thrown it away while the last piece was worked on.
        text = await asyncio.to_thread(said.finish)
        await _last(ws, {"type": "done", "reason": reason, "text": text})
    finally:
        receiver.cancel()
        log.info("dictation: over ms=%d reason=%s", said.ms, reason or "lost")
