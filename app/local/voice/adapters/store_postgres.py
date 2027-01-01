"""SessionStore over Postgres: wake_events, meetings, segments, the reply chain's turn rows and
the gate records (app/local/gate_records.py).
Also the delegate lane's task rows (delegate_tasks), written by PostgresDelegateTaskStore.

A voice session is a meeting with origin "wake", created and stopped through the same
MeetingStore calls the mic button uses, then finalised like any other meeting. Segments are
upserted and published on meeting_bus as transcript.stable, as the live WebSocket path does.

Every connection is borrowed through scoped_pool() (adapters/scope.py): with tenant isolation on
these writes only happen inside the session's tenant scope, which the host enters. The session
row records who and what the session ran for: tenant, product, device and profile version, read
from the session in scope.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime

from voxscribe.session.ports import ReplyOutcome, TranscriptSegment, TurnRecord

from app.local import gate_records, reply_chain
from app.local.observability import trace as traces
from app.local.places.kept import unsaid
from app.local.record import recorder
from app.local.voice import replying
from app.local.voice.adapters.scope import scoped_pool
from app.local.voice.barge_in import Interruption
from app.local.voice.delegate_lane import OPEN_STATUSES, DelegateTask, TaskStatus
from app.local.voice.host import current_session

log = logging.getLogger("app.local.voice.store")

# Why the one who answers was chosen, for the record. Any other route is a rule's.
_WHY = {"llm": "no_rule", "delegate": "needs_work", "closing": "said_to_vox", "repeat": "said_to_vox", "length": "said_to_vox", "gate_fault": "fault"}

CONSENT_VERSION = "wake-v1"        # consent is captured by arming the wake word
WAKE_EVENT_PHRASE = "hey_vox"      # wake_events.phrase, as written before T02
SESSION_TITLE = "Conversation"     # its time is in startedAt: the app shows it in the person's own time zone


def _now_z() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class PostgresSessionStore:
    def __init__(self, app) -> None:
        self._app = app

    @property
    def _pool(self):
        return scoped_pool(self._app)

    def _meetings(self):
        from app.local.store_meetings import MeetingStore

        return MeetingStore(self._pool)

    async def record_wake(self, *, score: float, accepted: bool, reject_reason: str | None,
                          detector: str | None, speech_ratio: float | None,
                          session_id: str | None = None) -> None:
        """One wake_events row per candidate, accepted or not. Never raises."""
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO wake_events (id, phrase, confidence, triggered_at, "
                    "started_meeting_id, accepted, reject_reason, detector, speech_ratio) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (str(uuid.uuid4()), WAKE_EVENT_PHRASE, float(score), _now_z(), session_id,
                     accepted, reject_reason, detector, speech_ratio),
                )
                await conn.commit()
        except Exception:
            log.exception("voice store: failed to record wake event accepted=%s", accepted)

    async def create_session(self, wake_score: float, *, detector: str | None = None,
                             speech_ratio: float | None = None) -> str:
        meeting_id = str(uuid.uuid4())
        store = self._meetings()
        await store.create_meeting(meeting_id=meeting_id,
                                   title=SESSION_TITLE,
                                   origin="wake", client_request_id=f"wake-{meeting_id}")
        session = current_session()
        async with self._pool.connection() as conn:
            await conn.execute("UPDATE meetings SET consent_version=%s, consent_at=%s WHERE id=%s",
                               (CONSENT_VERSION, _now_z(), meeting_id))
            if session is not None:
                await conn.execute(
                    "UPDATE meetings SET tenant=%s, product=%s, device=%s, profile_version=%s"
                    " WHERE id=%s",
                    (session.tenant, session.product or None, session.device or None,
                     session.profile_version or None, meeting_id))
            await conn.commit()
        await self.record_wake(score=wake_score, accepted=True, reject_reason=None,
                               detector=detector, speech_ratio=speech_ratio,
                               session_id=meeting_id)
        await self._start(meeting_id)
        recorder(self._app).began("voice", meeting_id, persona=session.profile_version or None if session is not None else None,
                                  prompts=reply_chain.instructions_version(getattr(session, "expressiveness", "plain"), bool(getattr(getattr(self._app.state, "settings", None), "one_vox", False))))
        return meeting_id

    async def _start(self, session_id: str) -> None:
        await self._meetings().start_meeting(session_id)

    async def _stop(self, session_id: str) -> bool:
        """Stop the session's meeting. True when this call did it."""
        _meeting, stopped_now = await self._meetings().stop_once(session_id)
        return stopped_now

    async def add_segment(self, session_id: str, segment: TranscriptSegment) -> None:
        from app.local import meeting_bus
        from app.local.models import Segment

        db = Segment(id=segment.id, startMs=segment.start_ms, endMs=segment.end_ms,
                     source=segment.source, speaker=segment.speaker, text=unsaid(segment.text),
                     state=segment.state)
        try:
            await self._meetings().upsert_segment(session_id, db)
        except Exception:
            log.exception("voice store: failed to persist segment")
        await meeting_bus.publish(session_id, "transcript.stable", {
            "id": db.id, "startMs": db.startMs, "endMs": db.endMs, "source": db.source,
            "speaker": db.speaker, "text": db.text, "state": db.state,
        })

    async def begin_turn(self, session_id: str, turn_n: int, text: str, *,
                         turn_id: str | None = None) -> TurnRecord:
        taken_up = traces.now_ms()
        replying.heard()
        model, mode = reply_chain.reply_settings(getattr(self._app.state, "settings", None))
        rec = await reply_chain.begin_reply(self._pool, session_id, turn_n, text,
                                            model=model, mode=mode, turn_id=turn_id)
        # PL09: the gate's heard record, with the policy version, before anything is played.
        # When it cannot be written, rec.heard_written stays False and the turn's gate decides
        # whether the reply may be spoken (TurnGate.for_turn).
        stamp = self._gate_policy().stamp
        await gate_records.record_heard(self._pool, rec, stamp)
        traces.begin(self._app, turn_id=rec.turn_id, session_id=session_id, text=text, policy=stamp,
                    since_ms=taken_up)
        recorder(self._app).turn("voice", session_id, rec.turn_id)
        return TurnRecord(session_id=session_id, turn_n=turn_n, turn_id=rec.turn_id, handle=rec)

    async def flush_gate_records(self, turn: TurnRecord, *, decision: str | None,
                                 category: str | None, ended: str) -> None:
        """The reply's gate journal and its outcome row, in their own transaction. This extends
        the SessionStore port in this server: the host calls it however the reply ended
        (`ended`: complete, interrupted, cancelled or failed). A failed write is logged by the
        ledger, not raised; outside the session's tenant scope the pool itself refuses."""
        await gate_records.flush_reply(self._pool, turn.handle, decision=decision,
                                       category=category, ended=ended)
        if (trace := traces.current()) is not None:
            trace.close(turn.handle.gate_events, decision=decision, category=category, ended=ended)
            recorder(self._app).routed(turn.turn_id, trace.route, _WHY.get(trace.route, "said_to_vox" if trace.route.startswith("control.") else "rule"))
        history = getattr(current_session(), "history", None)
        recorder(self._app).over(turn.turn_id, ended, left_out=history.begins() if hasattr(history, "begins") else None)

    async def record_decisions(self, turn: TurnRecord) -> bool:
        """The reply's evaluations so far, written before the sentence they decided is sent to a
        client elsewhere. This extends the SessionStore port in this server. False when they could
        not be written."""
        return await gate_records.flush_journal(self._pool, turn.handle)

    async def record_initiated(self, item_id: str, events, *, decision: str | None,
                               category: str | None) -> None:
        """The gate records of a line the device said on its own (a reminder or timer that came
        due, PL46): its own ledger session `due:<item id>`, in the tenant's schema. This extends
        the SessionStore port in this server. A failed write is logged by the ledger."""
        rec = gate_records.InitiatedRecord(item_id, self._gate_policy().stamp, list(events))
        await gate_records.flush_initiated(self._pool, rec, decision=decision, category=category)

    def _gate_policy(self):
        from app.local.voice.adapters.gate_policy import session_policy

        return session_policy(self._app)

    async def turn_receipts(self, session_id: str, turn_id: str | None) -> list[str]:
        """The receipts the gate's action-claim rule reads (PL43): the tools with an executed
        write receipt for this turn, or for the turn that confirmed them. This extends the
        SessionStore port in this server; a failed lookup raises and the gate fails closed."""
        from app.local.tools import audit

        return await audit.turn_receipts(self._pool, session_id, turn_id)

    async def unanswered_readback(self, session_id: str) -> tuple[str, str | None, bool] | None:
        """The read-back this session still had unanswered when it ended (audit.unanswered_readback).
        This extends the SessionStore port in this server."""
        from app.local.tools import audit

        return await audit.unanswered_readback(self._pool, session_id)

    async def session_tools(self, session_id: str) -> list[str]:
        """The port's session-wide lookup: every executed write receipt in the session. The
        host's gate does not read it (a receipt from another turn backs nothing)."""
        from app.local.tools import audit

        return await audit.session_receipts(self._pool, session_id)

    async def add_turn(self, turn: TurnRecord, outcome: ReplyOutcome, *, turn_end_ms: int,
                       asr_final_ms: int | None = None,
                       interruption: Interruption | None = None) -> None:
        """interruption: set when a barge-in cut the reply short (T13); outcome.text is then
        what was heard, and the heard and full texts are written beside it."""
        await reply_chain.finish_reply(
            self._pool, turn.handle, reply_text=unsaid(outcome.text), decision=outcome.decision,
            category=outcome.category, turn_end_ms=turn_end_ms, asr_final_ms=asr_final_ms,
            llm_request_sent_ms=outcome.started_ms, llm_first_token_ms=outcome.first_sentence_ms,
            tts_first_audio_ms=outcome.first_audio_ms, playback_end_ms=outcome.playback_end_ms,
            played_text=unsaid(interruption.played_text) if interruption else None,
            full_text=unsaid(interruption.full_text) if interruption else None)
        recorder(self._app).first(turn.turn_id, outcome.first_sentence_ms - turn_end_ms if outcome.first_sentence_ms is not None else None, token_ms=getattr(traces.current(), "first_token_ms", None))
        if (trace := traces.current()) is not None:
            for kind, at in (("first_sentence", outcome.first_sentence_ms), ("first_audio", outcome.first_audio_ms)):
                if at is not None:
                    trace.add(kind, duration_ms=at - turn_end_ms)

    async def heard_only(self, turn: TurnRecord, *, played: str, full: str) -> None:
        """A client elsewhere says that the person heard only `played` of a reply that is on record as sent. The row
        then reads as one that was cut short on this machine. This extends the SessionStore port in this server."""
        try:
            async with self._pool.connection() as conn:
                await conn.execute("UPDATE replies SET text=%s, barge_in=true, played_text=%s, full_text=%s WHERE id=%s",
                                   (unsaid(played), unsaid(played), unsaid(full), turn.handle.reply_id))
                await conn.commit()
        except Exception as exc:  # noqa: BLE001 - the conversation itself is put right in memory
            log.error("voice store: what was heard was not written error=%s", type(exc).__name__)

    async def discard_session(self, session_id: str) -> None:
        """Silent close: the session heard no genuine speech in turn 1, so it was never a real
        meeting. Its wake_events row is kept for audit with the link cleared; the meeting row
        and everything hanging off it (segments) are deleted. Never raises."""
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    "UPDATE wake_events SET started_meeting_id=NULL WHERE started_meeting_id=%s",
                    (session_id,))
                await conn.execute("DELETE FROM meetings WHERE id=%s", (session_id,))
                await conn.commit()
            recorder(self._app).dropped_silently("voice", session_id)
            log.info("voice store: silent close, meeting deleted meeting_id=%s", session_id)
        except Exception:
            log.exception("voice store: silent close cleanup failed meeting_id=%s", session_id)

    async def close_session(self, session_id: str) -> None:
        """stop_once, then finalise exactly as the WebSocket path does."""
        from app.local import meeting_bus
        from app.local.finalize import schedule_finalize

        recorder(self._app).ended("voice", session_id, "unknown")       # a client's session has said before how it ended
        try:
            stopped_now = await self._stop(session_id)
        except Exception:
            log.exception("voice store: stop_once failed meeting_id=%s", session_id)
            stopped_now = False
        if stopped_now:
            await meeting_bus.publish(session_id, "status", {"state": "processing"})
            schedule_finalize(self._app, session_id)
            log.info("voice store: finalize scheduled meeting_id=%s", session_id)
        else:
            log.info("voice store: session already stopped meeting_id=%s", session_id)


class ClientSessionStore(PostgresSessionStore):
    """Sessions of voice clients elsewhere. A meeting that records holds the tenant's one recording
    slot, which belongs to a microphone of this machine: a session that took it would be refused
    while a scribe records, or would stop one from starting (VOX-RPL-009). These sessions record no
    audio, so theirs is `processing` from the start: a restart finishes it like any other meeting
    whose recording is over (finalize.recover_unfinished)."""

    async def _start(self, session_id: str) -> None:
        await self._set("status='processing', started_at=%s", session_id, "status='scheduled'")

    async def _stop(self, session_id: str) -> bool:
        return await self._set("ended_at=%s", session_id,
                               "status='processing' AND ended_at IS NULL")

    async def _set(self, change: str, session_id: str, when: str) -> bool:
        now = _now_z()
        async with self._pool.connection() as conn:
            row = await (await conn.execute(
                f"UPDATE meetings SET {change}, updated_at=%s WHERE id=%s AND {when}"
                " RETURNING id", (now, now, session_id))).fetchone()
            await conn.commit()
        return row is not None


class PostgresDelegateTaskStore:
    """One delegate_tasks row per lane task, rewritten on every state change. Never raises."""

    RECOVER_S = 12 * 3600       # an older undelivered task is only history

    def __init__(self, app) -> None:
        self._app = app
        self._order = asyncio.Lock()     # writes land in the order the changes happened

    async def save(self, task: DelegateTask) -> None:
        delivered = task.status is TaskStatus.DELIVERED
        async with self._order:
            try:
                async with scoped_pool(self._app).connection() as conn:
                    await conn.execute(
                        "INSERT INTO delegate_tasks"
                        " (id, session_id, request, status, result, delivered_at, task_id)"
                        " VALUES (%s, %s, %s, %s, %s, CASE WHEN %s THEN now() END, %s)"
                        " ON CONFLICT (id) DO UPDATE SET status = EXCLUDED.status,"
                        " result = EXCLUDED.result, delivered_at ="
                        " COALESCE(delegate_tasks.delivered_at, EXCLUDED.delivered_at)",
                        (task.task_id, task.session_id, task.request, task.status.value,
                         unsaid(task.result), delivered, task.task_id),
                    )
                    await conn.commit()
            except Exception:
                log.exception("voice store: failed to write delegate task=%s status=%s",
                              task.task_id, task.status.value)

    async def undelivered(self, device: str) -> list[tuple[DelegateTask, float]]:
        """Tasks sessions on `device` started that nobody has heard the end of, oldest first, each
        with its age in seconds. Read once after a start, when no lane holds them any more."""
        open_statuses = [s.value for s in OPEN_STATUSES]
        try:
            async with scoped_pool(self._app).connection() as conn:
                rows = await (await conn.execute(
                    "SELECT t.task_id, t.request, t.status, t.result, t.session_id,"
                    " extract(epoch FROM now() - t.created_at)::float8"
                    " FROM delegate_tasks t JOIN meetings m ON m.id = t.session_id"
                    " WHERE m.device = %s AND t.status = ANY(%s)"
                    " AND t.created_at > now() - make_interval(secs => %s)"
                    " ORDER BY t.created_at", (device, open_statuses, self.RECOVER_S))).fetchall()
        except Exception:
            log.exception("voice store: undelivered delegate tasks not read")
            return []
        return [(DelegateTask(task_id=tid, request=request, status=TaskStatus(status),
                              result=result, session_id=session_id), age)
                for tid, request, status, result, session_id, age in rows]
