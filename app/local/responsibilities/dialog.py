"""The talk about standing work, by voice and typed (VOX-WCH-001, 005 to 008). Rules only, asked before any model.

    "watch the news for ..."        what is missing is asked once; then the read-back; it starts on the next turn's yes
    yes                             it is saved, the first look is made while the person waits, and only then "I have started."
    "stop watching ...", "pause",   one watch; with several that fit, which one is asked
    "keep going", "every hour"
    "what are you watching?"        told from rows (report.py)
    "should I sell?"                no advice, kindly, while there is a watch it can be about

One for the engine: a conversation is a session of the voice, or a thread of Ask. What waits for an answer is in memory only and
is forgotten after ANSWER: until the yes there is nothing to keep.
"""
from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from app.local import events as stream
from app.local.responsibilities import events as ev
from app.local.responsibilities import lines, questions, report, service, sources, words
from app.local.responsibilities import store as s
from app.local.responsibilities.look import now_of
from app.local.tools import runtime
from app.local.tools.network import product_mode
from app.local.tools.runtime import CallContext, ToolResult
from app.local.tools.watching import WATCH_CHANGE, WATCH_LOOK, WATCH_START, WATCH_STOP
from app.local.voice import spoken_time as st
from app.local.voice.reminder_dialog import quiet_hours_policy
from app.local.voice.reminder_store import device_zone, zone

log = logging.getLogger("app.local.responsibilities")

ROUTE = "watch"
ANSWER = timedelta(minutes=2)
LATELY = timedelta(days=1)
_MISSING, _READ_BACK, _WAKE, _GO_ON, _WHICH = "missing", "read_back", "wake", "go_on", "which"
_ADVICE = re.compile(r"\b(?:should|shall|can|could|must|do) i (?:\w+ ){0,2}(?:buy|sell|hold|short|keep|dump|invest)\b"
                     r"|\b(?:good|right|best) (?:time|moment|idea) to (?:buy|sell)\b|\bwhat (?:should|shall|do) i do with (?:my|the) (?:shares?|stocks?)\b"
                     r"|\b(?:buy|sell) (?:them|it|my shares?|the shares?|the stock)\b", re.IGNORECASE)

Said = list[str] | AsyncIterator[str]


@dataclass(frozen=True)
class _Open:
    """A question of ours that waits for the next turn."""

    kind: str
    at: datetime
    request: words.Request | None = None
    args: dict | None = None
    watch_id: str | None = None
    order: str | None = None
    every_s: int | None = None


class WatchDialog:
    def __init__(self, app) -> None:
        self._app = app
        self._open: dict[str, _Open] = {}

    @classmethod
    def of(cls, app) -> WatchDialog:
        dialog = getattr(app.state, "watch_dialog", None)
        if dialog is None:
            dialog = app.state.watch_dialog = cls(app)
        return dialog

    def has_pending(self, session_id: str) -> bool:
        waits = self._open.get(session_id)
        return waits is not None and now_of(self._app) - waits.at <= ANSWER

    def forget(self) -> None:
        """The device now serves somebody else, or their data was erased."""
        self._open.clear()

    @property
    def _store(self) -> s.Store:
        return s.Store.for_app(self._app)

    @property
    def _tz(self):
        return zone(device_zone(getattr(self._app.state, "settings", None)))

    def _wait(self, session_id: str, kind: str, **more) -> None:
        now = now_of(self._app)
        for old in [k for k, x in self._open.items() if now - x.at > ANSWER]:
            del self._open[old]
        self._open[session_id] = _Open(kind, now, **more)

    async def handle(self, text: str, *, session_id: str, turn_id: str | None, busy_with: Sequence[str] = ()) -> Said | None:
        """The sentences, or None when the words are not about standing work."""
        if product_mode(self._app) != "personal":
            return None
        ctx = CallContext(session_id, turn_id)
        waits = self._open.pop(session_id, None)
        if waits is not None and now_of(self._app) - waits.at <= ANSWER and (said := await self._answered(waits, text, ctx)) is not None:
            return said
        if (kind := questions.asked(text)) is not None:
            log.info("responsibilities: asked=%s", kind)
            return await report.answer(self._app, kind, busy_with=busy_with)
        for told in getattr(self._app.state, "also_told", ()):      # other work of Vox that is told from rows by rule, typed and spoken alike (staff/say.py)
            if (said := await told(text)) is not None:
                return said
        asked = words.request(text, now=now_of(self._app), tz=self._tz)
        if asked is not None:
            return await self._take(asked, ctx)
        if (order := words.order(text)) is not None:
            return await self._order(*order, words.every(text), ctx)
        if _ADVICE.search(text) and (await self._store.live() or await self._store.ended(now_of(self._app) - LATELY)):
            return [lines.ADVICE]
        return None

    # ── handing it over ──────────────────────────────────────────────────────

    async def _take(self, asked: words.Request, ctx: CallContext) -> list[str]:
        if asked.missing is not None:
            self._wait(ctx.session_id, _MISSING, request=asked)
            return [asked.missing]
        refused = await runtime.preflight(self._app, WATCH_LOOK, ctx)
        if refused is not None:             # the network is off here, or for this person: said before anything is agreed
            return [refused.line]
        same = await self._store.same(asked.subject, asked.role, asked.event, asked.event_words)
        if same is not None:
            return [lines.THERE, *await report.Report(self._app).watch(same)]
        if len(await self._store.live()) >= s.MOST_WATCHES:
            return [lines.TOO_MANY]
        every_s = asked.every_s or self._app.state.settings.watch_every_s
        if asked.until is None and (lasts := getattr(self._app.state, "watch_lasts", None)) is not None:       # with the staff board each watch has an end (staff/chief.py), and it is read back
            asked = replace(asked, until=now_of(self._app) + lasts)
        topic = ev.topic(asked.subject, asked.role, asked.event, asked.event_words)
        args = {"text": topic[:300], "every_s": every_s}
        said = lines.read_back(topic, sources.names(sources.usual(self._app)), every_s, asked.until, asked.shares, now=now_of(self._app), tz=self._tz)
        out = await runtime.propose(self._app, WATCH_START, args, ctx, read_back=" ".join(said))
        if out.status != "proposed":
            return [out.line]
        self._wait(ctx.session_id, _READ_BACK, request=replace(asked, every_s=every_s), args=args)
        return said

    async def _answered(self, waits: _Open, text: str, ctx: CallContext) -> Said | None:
        """None: it was no answer, and is a turn like any other."""
        kind, more = st.classify_reply(text)
        yes, no = kind is st.ReplyKind.YES and not more, kind is st.ReplyKind.NO and not more
        if waits.kind == _MISSING:
            if no:
                return [lines.LEFT]
            whole = words.completed(waits.request, text)
            if whole is not None:
                return await self._take(whole, ctx)
            return None if questions.asked(text) or words.request(text, now=now_of(self._app), tz=self._tz) else [lines.NO_SUBJECT]
        if waits.kind == _READ_BACK:
            if yes:
                return self._start(waits, replace(ctx, confirm_turn_id=ctx.turn_id))
            await runtime.decline(self._app, WATCH_START, waits.args, ctx, "no" if no else "other_words")
            if no:
                return [lines.LEFT]
            every_s = words.every(text)     # "yes, but every hour" is asked once more with the change
            return await self._take(replace(waits.request, every_s=every_s), ctx) if every_s is not None else None
        if waits.kind == _WAKE and (yes or no):
            if yes:
                await self._write(WATCH_CHANGE, {"id": waits.watch_id, "what": "wakes"}, ctx, lambda: service.change(self._app, waits.watch_id, wakes=True))
            return [lines.MAY if yes else lines.MAY_NOT]
        if waits.kind == _GO_ON and (yes or no):
            return ["Okay, I go on."] if yes else await self._do(words.STOP, waits.watch_id, None, ctx)
        if waits.kind == _WHICH:
            fits = self._fitting(await self._candidates(waits.order), text)
            return await self._do(waits.order, fits[0].id, waits.every_s, ctx) if len(fits) == 1 else None
        return None

    async def _start(self, waits: _Open, ctx: CallContext) -> AsyncIterator[str]:
        asked, made = waits.request, []

        async def save(_args: dict) -> ToolResult:
            w, new = await self._store.create(words=asked.words[:1000], subject=asked.subject, role=asked.role, event=asked.event, event_words=asked.event_words,
                                              every_s=asked.every_s, until_at=asked.until, now=now_of(self._app))
            made.extend((w, new))
            return ToolResult({"id": w.id}, ref=w.id)

        out = await runtime.call(self._app, WATCH_START, waits.args, ctx, save)
        if not out.executed or out.receipt is None and not made:
            yield lines.NOT_SAVED
            return
        w, new = made
        if not new:
            yield lines.THERE
            return
        yield lines.LOOKING
        begun = await service.begin(self._app, w)
        connected = stream.somebody_listens()
        log.info("watch: begun id=%s looked=%s connected=%s", w.id, begun.looked, connected)
        if not begun.looked:
            yield lines.NO_SOURCE
        elif not connected:
            yield lines.NO_CHANNEL
        else:
            yield lines.STARTED
        if begun.already is not None:
            self._wait(ctx.session_id, _GO_ON, watch_id=w.id)
            yield begun.already
            return
        if not any(x.record for x in sources.for_watch(self._app, w)):
            yield lines.NO_RECORD
        if quiet_hours_policy(self._app)[0] is not None:
            self._wait(ctx.session_id, _WAKE, watch_id=w.id)
            yield lines.MAY_I_WAKE

    # ── a watch that is there ────────────────────────────────────────────────

    async def _candidates(self, order: str) -> list[s.Watch]:
        live = await self._store.live()
        if order in (words.RESUME, words.AGAIN):
            return [w for w in live if w.state == s.PAUSED] or await self._store.ended(now_of(self._app) - LATELY)
        return [w for w in live if w.state != s.PAUSED or order == words.STOP]

    @staticmethod
    def _fitting(watches: list[s.Watch], what: str) -> list[s.Watch]:
        """Those whose words were said; all of them when none was named."""
        named = set(ev.content(what)) - {"one", "watch", "watches", "watching", "all", "please"}
        if not named:
            return watches
        close = [(len(named & set(ev.content(f"{lines.topic(w)} {w.words}"))), w) for w in watches]
        best = max((n for n, _ in close), default=0)
        return [w for n, w in close if n == best and n > 0]

    async def _order(self, order: str, what: str, every_s: int | None, ctx: CallContext) -> list[str] | None:
        watches = await self._candidates(order)
        if order == words.ENOUGH:           # only as an answer to a sign that was told
            signs = [w for w in watches if any(f.fate in (s.TOLD, s.ALREADY) for f in await self._store.findings(w.id))]
            return await self._do(words.STOP, signs[0].id, None, ctx) if len(signs) == 1 else None
        if order == words.AGAIN:            # "go on" is said for many reasons
            asked = [w for w in await self._store.live() if w.asked_at is not None and now_of(self._app) - w.asked_at < LATELY]
            if asked or not watches or what and not self._fitting(watches, what):
                return ["Okay, I go on."] if asked else None
        if order == words.CHANGE and every_s is None or not watches and order != words.STOP:
            return None
        if not watches:
            return [report.NOT_WATCHING]
        if re.match(r"\s*(?:all|every|both)\b", what, re.IGNORECASE) and order in (words.STOP, words.PAUSE):
            return [x for w in watches for x in await self._do(order, w.id, every_s, ctx)][:4]
        fits = self._fitting(watches, what)
        if order in (words.RESUME, words.AGAIN) and not what:
            fits = fits[:1]                 # the one that ended last
        if not fits:
            return [f"I'm not watching {what} for you."]
        if len(fits) > 1:
            self._wait(ctx.session_id, _WHICH, order=order, every_s=every_s)
            return [f"Which one: {'; or '.join(lines.topic(w) for w in fits[:4])}?"]
        return await self._do(order, fits[0].id, every_s, ctx)

    async def _write(self, tool: str, args: dict, ctx: CallContext, act) -> bool:
        async def execute(_args: dict) -> ToolResult:
            if await act() is None:
                raise runtime.ToolFailed("gone")
            return ToolResult({"id": args["id"]}, ref=args["id"])
        return (await runtime.call(self._app, tool, args, ctx, execute)).executed

    async def _do(self, order: str, watch_id: str, every_s: int | None, ctx: CallContext) -> list[str]:
        w = await self._store.get(watch_id)
        if w is None:
            return [report.NOT_WATCHING]
        topic = lines.topic(w)
        if order in (words.STOP, words.PAUSE):
            rest = order == words.PAUSE
            ok = await self._write(WATCH_STOP, {"id": watch_id, "state": s.PAUSED if rest else s.CANCELLED}, ctx,
                                   lambda: service.stop(self._app, watch_id, pause=rest))
            return ["I could not stop that just now." if not ok else f"The watch for {topic} {'is paused' if rest else 'has ended'}."]
        if order == words.CHANGE:
            ok = await self._write(WATCH_CHANGE, {"id": watch_id, "what": "every"}, ctx, lambda: service.change(self._app, watch_id, every_s=every_s))
            return [f"From now on I look {lines.how_often(every_s)} for {topic}." if ok else "I could not change that just now."]
        ok = await self._write(WATCH_CHANGE, {"id": watch_id, "what": "resumed"}, ctx, lambda: service.again(self._app, watch_id))
        return [f"The watch for {topic} goes on, with what it knows." if ok else "I could not change that just now."]
