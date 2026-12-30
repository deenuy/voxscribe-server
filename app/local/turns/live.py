"""The conversations that are open, when something is forgotten (VOX-AGT-024 item 12, app/local/memory_store/forgetting.py).

    purge(app, purge)   awaited by the forgetting before it returns. In every open conversation of this person the turns that held the
                        thing are gone, the summary of what fell out of the window is made from what is left (one.folded, at the next
                        turn), the notes and the profile in the instructions are the new ones, drafts and lookups are stopped, and a
                        reply that is being given elsewhere is stopped. What cannot be cleaned is emptied
    answer(...)         the router's answer to a turn, checked: the conversation is clean before the instructions are written, and each
                        sentence is said only while nothing was forgotten since. A reply that was begun before is begun again when
                        nothing of it was said, and else ends there

The check costs a comparison of two numbers. A turn waits only while somebody is forgetting something at this very moment.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace

from voxscribe.session.ports import ReplyStream

from app.local import epoch, tenancy
from app.local.memory_store import forgetting, profile
from app.local.notes import lately as notes
from app.local.turns import one
from app.local.voice.held import History
from app.local.voice.host import SessionContext, current_session

log = logging.getLogger("app.local.turns.live")

OF_MODEL = ("llm", "pre_stream")
DROPPED = "I left that, because you asked me to forget something meanwhile. Ask me again if you still need it."
WAIT_S = 1.0                    # for a conversation that is writing its row


@dataclass
class _Open:
    context: SessionContext
    delegate: object            # the turn router that answers in it
    tenant: str | None


def _open(app) -> dict[str, _Open]:
    found = getattr(app.state, "open_conversations", None)
    if found is None:
        found = app.state.open_conversations = {}
    return found


def closed(app, session_id: str) -> None:
    _open(app).pop(session_id, None)


# ── a forgetting ─────────────────────────────────────────────────────────────

async def purge(app, gone: forgetting.Purge) -> None:
    tenant, me = tenancy.current_tenant(), current_session()
    profile.drop()
    stopped = _stop(app, tenant, me)
    for session_id, held in [(k, v) for k, v in _open(app).items() if v.tenant == tenant]:
        try:
            await _clean(app, session_id, held, gone, unfinished=held.context is me or id(held.context) in stopped)
        except Exception as exc:  # noqa: BLE001 - what cannot be cleaned is emptied
            log.warning("live: a conversation was emptied, it could not be cleaned error=%s", type(exc).__name__)
            _empty(app, session_id, held.context, unfinished=held.context is me or id(held.context) in stopped)
    await _runs(app, gone)
    try:
        await profile.build(app)
    except Exception as exc:  # noqa: BLE001 - nothing is held, and the next answer that asks makes it
        log.warning("live: the profile was not made error=%s", type(exc).__name__)
    log.info("live: conversations cleaned=%d", len(_open(app)))


async def _clean(app, session_id: str, held: _Open, gone: forgetting.Purge, *, unfinished: bool) -> None:
    ctx = held.context
    if (forget := getattr(held.delegate, "forgotten", None)) is not None:
        forget()
    s = one.of(app, session_id)
    if s is not None:
        async with asyncio.timeout(WAIT_S), s.lock:
            one.let_go(s)
    said = list(ctx.history)
    holds = await forgetting.holding(app.state.store.pool, gone, [str(m.get("content") or "") for m in said])
    history, left, theirs = ctx.history, [], False       # `theirs`: the person's words of this exchange went, and the answer goes with them
    for n, message in enumerate(said):
        turn = history.turn_of(message) if isinstance(history, History) else None
        mine = message.get("role") != "user"
        drop = holds[n] or turn in gone.turns and turn is not None or mine and (theirs or turn in gone.answers and turn is not None)
        if not mine:
            theirs = drop or n + 1 < len(said) and said[n + 1].get("role") != "user" and holds[n + 1]
            drop = theirs
        if not drop:
            left.append(message)
    _keep(ctx, left, gone.epoch, closed=unfinished)
    ctx.settings = replace(ctx.settings, style=await _style(app, ctx.settings.style))
    ctx.echo_text = ctx.echo_question = ctx.played_text = ""


def _keep(ctx: SessionContext, messages: list[dict], at: int, *, closed: bool = False) -> None:
    if isinstance(ctx.history, History):
        ctx.history.only(messages, at)
        ctx.history.closed = closed         # the turn under way, the request itself or a reply that was stopped, holds it too: it is not added
    else:
        ctx.history[:] = messages


def _empty(app, session_id: str, ctx: SessionContext, *, unfinished: bool = False) -> None:
    if (s := one.of(app, session_id)) is not None:
        one.let_go(s)
    _keep(ctx, [], epoch.now(), closed=unfinished)
    ctx.settings = replace(ctx.settings, style="")
    ctx.echo_text = ctx.echo_question = ctx.played_text = ""


async def _style(app, style: str) -> str:
    """The instructions of a conversation, with the notes on earlier ones and the picture of the person as they are now."""
    if not style:
        return style
    parts, now = style.split("\n\n"), await notes.lately(app)
    parts = [now if p.startswith(notes.LEAD) else p for p in parts]
    style = "\n\n".join(p for p in parts if p)
    return profile.restyled(app, style) or style


def _stop(app, tenant: str | None, me: SessionContext | None) -> set[int]:
    """The draft of an answer, and every reply that is being given but the one to the request itself: in a voice client's conversation
    and on the engine's own speaker. The ids of the contexts in which a turn was stopped."""
    sessions, by_client, stopped, theirs = getattr(app.state, "client_sessions", None), False, set(), set()
    if sessions is not None:
        sessions._drafts.drop(tenant)
        for s in list(sessions._open.values()):
            by_client = by_client or s.context is me
            theirs.add(id(s.context))
            if s.context.tenant == tenant and s.context is not me:
                s.last_reply = []                       # "say that again"
                if s.turn is not None and s.turn.done is None:
                    s.turn.stop()
                    stopped.add(id(s.context))
    out = getattr(getattr(getattr(app.state, "voice_host", None), "ports", None), "audio_out", None)
    if getattr(out, "is_playing", False) and (me is None or by_client):
        with contextlib.suppress(Exception):
            out.stop_playback()
        stopped |= {id(v.context) for v in _open(app).values()} - theirs
    return stopped


async def _runs(app, gone: forgetting.Purge) -> None:
    """Work in the background that was given one of the items is stopped."""
    if not gone.runs:
        return
    from app.local.agents import records as runs
    from app.local.agents.lane import agent_runner
    from app.local.agents.store import AgentStore

    store = AgentStore.for_app(app)
    for run in await store.open_runs():
        if run.id in gone.runs:
            with contextlib.suppress(runs.NotAllowed):          # it ended at this moment
                await store.move_run(run.id, runs.CANCELLED)
                agent_runner(app).notify(run.id)


# ── a turn ───────────────────────────────────────────────────────────────────

async def _ready(app, router, session_id: str, turn_id: str | None) -> tuple[SessionContext | None, bool]:
    """The conversation is clean, whatever happened: (its context, whether something was forgotten since its last turn was prepared)."""
    calm, ctx = await epoch.settled(), current_session()
    if ctx is None:
        return None, not calm
    if ctx.session_id == session_id:
        _open(app)[session_id] = _Open(ctx, router, tenancy.current_tenant())
    history = ctx.history
    if not isinstance(history, History):
        return ctx, not calm
    history.turn, history.closed = turn_id, False
    if not calm or history.epoch != epoch.now():
        _empty(app, session_id, ctx)
        return ctx, True
    return ctx, False


async def answer(app, router, text: str, session_id: str, *, turn_id: str | None, history, speculation, more: dict) -> ReplyStream:
    ctx, changed = await _ready(app, router, session_id, turn_id)
    began = epoch.now()
    if speculation is not None and getattr(speculation, "epoch", began) != began:
        speculation.cancel()
        speculation = None
    if changed:
        more = more | {"system_prefix": None}           # what this conversation had noted about the person, from before
        if ctx is not None and history:
            history = ctx.history or None
    stream = await router.route_reply(text, session_id, turn_id=turn_id, history=history, speculation=speculation, **more)
    of_model = stream.source in OF_MODEL
    stamp = began if of_model else epoch.now()          # a rule's answer is as new as what the rule did, which may be the forgetting itself

    async def again() -> ReplyStream:
        await _ready(app, router, session_id, turn_id)
        return await router.route_reply(text, session_id, turn_id=turn_id, history=(ctx.history if ctx is not None else history) or None, speculation=None,
                                        **more | {"system_prefix": None, "system_note": None})
    stream.sentences = _while_true(stream.sentences, stamp, again if of_model else None)
    return stream


async def _while_true(sentences: AsyncIterator[str], stamp: int, again) -> AsyncIterator[str]:
    said = False
    try:
        async for sentence in sentences:
            if epoch.now() != stamp or epoch.busy():
                await epoch.settled()
                if epoch.now() != stamp:
                    break
            said = True
            yield sentence
        else:
            return
    finally:
        if (close := getattr(sentences, "aclose", None)) is not None:
            await close()
    log.info("live: a reply from before a forgetting was not given said=%s", said)
    if said:
        return
    if again is None:
        yield DROPPED
        return
    fresh, stamp = await again(), epoch.now()
    async for sentence in fresh.sentences:
        if epoch.now() != stamp:
            yield DROPPED
            return
        yield sentence
