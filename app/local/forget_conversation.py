"""Deleting one conversation with Vox, all of it, from whichever side it is asked for.

    delete(app, thread=...)     a conversation of the chat history (ask_runs.thread_id)
    delete(app, meeting=...)    a spoken conversation (meetings.id, origin 'wake'). False for anything else, such as a recording: that is not deleted here

A spoken conversation is kept twice: as a meeting with its turns, replies and transcript, and since migration 060 as rows of the chat history. Both
belong to one conversation and go together, in one transaction. What is under way in it is stopped first, so that nothing writes it down again.

GOES, WITH and STAYS name every table that holds the identifier of a conversation, a turn or a question. tests/test_forget_conversation.py compares
them with the database: a new table with such a column has to be put into one of them.

A log line has counts and identifiers, never a word.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field

from app.local import meeting_bus, pipeline, tenancy
from app.local.errors import ConflictError

log = logging.getLogger("app.local.forget_conversation")

SPOKEN = "wake"                 # meetings.origin of a conversation with Vox
STOP_S = 10.0                   # how long work that was stopped may take to end
STILL_OPEN = "this conversation is still going on and could not be ended. End it, and delete it then"

# The safety ledger of senior care and classroom is kept (regulated modes): it has identifiers, lengths and digests, and no word.
_KEPT_LEDGER = "mode NOT IN ('senior_care', 'seniorcare', 'classroom')"

# What goes, in this order. %(...)s are lists of identifiers (Conversation).
GOES: tuple[tuple[str, str], ...] = (
    ("notifications", "split_part(key, ':', 2) = ANY(%(works)s) AND kind = 'work'"),
    ("assignments", "source_kind = 'work' AND source_id = ANY(%(works)s)"),
    ("commitments", "state = 'suggested' AND source_kind = 'recording' AND source_ref IN (SELECT id FROM tasks WHERE meeting_id = ANY(%(meetings)s))"),
    ("memory_uses", "session_id = ANY(%(sessions)s) OR turn_id = ANY(%(turns)s) OR run_id = ANY(%(runs)s)"),
    ("memory_lineage", "turn_id = ANY(%(turns)s)"),
    ("memory_jobs", "payload->>'thread' = ANY(%(sessions)s)"),
    ("conversation_notes", "kind = 'ask' AND ref = ANY(%(threads)s) OR kind = 'voice' AND ref = ANY(%(meetings)s)"),
    ("tool_calls", "meeting_id = ANY(%(sessions)s) OR turn_id = ANY(%(turns)s) OR task_id = ANY(%(tasks)s)"),
    ("turn_records", "turn_id = ANY(%(turns)s)"),
    ("conversation_records", "kind = 'voice' AND ref = ANY(%(meetings)s) OR kind = 'chat' AND ref = ANY(%(threads)s)"),
    ("egress_log", "session_id = ANY(%(meetings)s) OR turn_id = ANY(%(turns)s) OR cause_ref = ANY(%(turns)s) OR cause_ref = ANY(%(runs)s) OR cause_ref = ANY(%(works)s)"),
    ("gate_records", f"session_id = ANY(%(ledger)s) AND {_KEPT_LEDGER}"),
    ("run_journal", "run_id::text = ANY(%(runs)s)"),
    ("run_states", "run_id::text = ANY(%(runs)s)"),
    ("proposals", "run_id::text = ANY(%(runs)s)"),
    ("agent_runs", "id::text = ANY(%(runs)s)"),
    ("works", "id::text = ANY(%(works)s)"),
    ("ask_runs", "thread_id::text = ANY(%(threads)s) OR turn_id = ANY(%(turns)s)"),
    ("meetings", f"id = ANY(%(meetings)s) AND origin = '{SPOKEN}'"),
)
# These go with their row of meetings or ask_runs: the database does it (ON DELETE CASCADE).
WITH = frozenset({"turns", "replies", "transcript_segments", "transcript_edits", "summaries", "tasks", "meeting_steps", "notes_blocks", "enhanced_blocks", "edit_commits",
                  "delegate_tasks", "latency_ledger", "gate_decisions", "meeting_attachments", "ask_actions"})
STAYS: dict[str, str] = {
    "memory_items": "what the person had remembered or approved is theirs until they forget it. What was only proposed from the conversation goes (Noticed.let_go)",
    "forget_log": "identifiers of what was forgotten",
    "reminders": "a reminder or a timer that they set still comes",
    "commitments": "a promise that they wrote down. Only a suggestion that nobody answered goes",
    "ideas": "a card of its own, which the person keeps. It lets go of the conversation",
    "pages": "a page that was made for them is kept under Pages, and has a button of its own to delete it",
    "routines": "goes on until it is ended. Its next result begins the conversation anew",
    "routine_runs": "the history of the routine",
    "routine_items": "the finds of the routine",
    "routine_owners": "which agent looks after the routine",
    "routine_alarms": "when the routine is due",
    "watch_alarms": "when a watch is due",
    "phone_sends": "that something went to the phone, without its words",
    "trace_records": "names of steps, counts and times, for 30 days. Never a word (observability/spans.py)",
    "ai_usage": "counts of a model's work, for 90 days. Never a word",
    "wake_events": "how sure the wake phrase was. It lets go of the conversation",
    "chat_threads": "the older chat about a recording, which no conversation with Vox uses",
    "chat_messages": "the same",
    "project_sources": "the files of a project", "source_chunks": "the text of a file", "source_labels": "the labels of a file",
    "periodic_jobs": "the clock of the engine's own work",
}


@dataclass
class Conversation:
    """Everything that carries its identifiers."""

    meetings: list[str] = field(default_factory=list)
    threads: list[str] = field(default_factory=list)
    asks: list[str] = field(default_factory=list)           # ask_runs.id
    turns: list[str] = field(default_factory=list)          # turns.id and ask_runs.id: a question is a turn for memory and tools
    tasks: list[str] = field(default_factory=list)          # of the delegate's lane, and the background runs
    runs: list[str] = field(default_factory=list)           # agent_runs.id
    works: list[str] = field(default_factory=list)

    @property
    def sessions(self) -> list[str]:
        """As tools and memory name them: the spoken one by its meeting, the typed one by its thread."""
        return [*self.meetings, *self.threads, *(f"ask:{x}" for x in (*self.threads, *self.asks))]

    @property
    def ledger(self) -> list[str]:
        return [*self.meetings, *(f"run:{x}" for x in self.runs)]

    def params(self) -> dict[str, list[str]]:
        return {"meetings": self.meetings, "threads": self.threads, "turns": self.turns, "tasks": self.tasks, "runs": self.runs, "works": self.works,
                "sessions": self.sessions, "ledger": self.ledger}


async def _ids(conn, sql: str, **params) -> list[str]:
    return [str(row[0]) for row in await (await conn.execute(sql, params)).fetchall()]


async def _find(conn, thread: str | None, meeting: str | None) -> Conversation | None:
    c = Conversation()
    if meeting is not None:
        c.meetings = await _ids(conn, "SELECT id FROM meetings WHERE id = %(m)s AND origin = %(o)s", m=meeting, o=SPOKEN)
        if not c.meetings:
            return None
        c.threads = await _ids(conn, "SELECT DISTINCT thread_id FROM ask_runs WHERE turn_id IN (SELECT id FROM turns WHERE meeting_id = ANY(%(m)s))", m=c.meetings)
    else:
        c.threads = [thread]
    c.meetings = await _ids(conn, "SELECT id FROM meetings WHERE origin = %(o)s AND (id = ANY(%(m)s) OR id IN (SELECT meeting_id FROM turns WHERE id IN"
                                  " (SELECT turn_id FROM ask_runs WHERE thread_id::text = ANY(%(t)s))))", o=SPOKEN, m=c.meetings, t=c.threads)
    c.asks = await _ids(conn, "SELECT id FROM ask_runs WHERE thread_id::text = ANY(%(t)s)", t=c.threads)
    c.turns = [*c.asks, *await _ids(conn, "SELECT id FROM turns WHERE meeting_id = ANY(%(m)s)", m=c.meetings)]
    c.runs = await _ids(conn, "SELECT id FROM agent_runs WHERE session_id = ANY(%(s)s) OR turn_id = ANY(%(t)s)", s=c.sessions, t=c.turns)
    c.tasks = [*c.runs, *await _ids(conn, "SELECT coalesce(task_id, id::text) FROM delegate_tasks WHERE session_id = ANY(%(m)s)", m=c.meetings)]
    c.works = await _ids(conn, "SELECT id FROM works WHERE thread_id::text = ANY(%(t)s)", t=c.threads)
    return c


# ── what is under way ────────────────────────────────────────────────────────


async def _ended(tasks) -> None:
    tasks = [t for t in tasks if t is not None and not t.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=STOP_S)


async def _stop_spoken(app, meeting: str) -> None:
    """The conversation is over, also while it is going on. The next words of its client begin another one."""
    host = getattr(app.state, "voice_host", None)
    if host is not None and host.snapshot().get("meeting_id") == meeting and host.binding.tenant == tenancy.current_tenant():
        await host.end_session()
        if host.snapshot().get("meeting_id") == meeting:
            raise ConflictError(STILL_OPEN)
    sessions = getattr(app.state, "client_sessions", None)
    if sessions is not None:
        s = sessions._open.get(meeting)
        if s is not None and s.context.tenant == tenancy.current_tenant():
            s.ended = True
            sessions._open.pop(meeting, None)
            if s.idle is not None:
                s.idle.cancel()
            await _ended([s.turn.task if s.turn is not None else None])
            if s.idle is not None:                  # the turn that ended just now set another
                s.idle.cancel()
        for key in [k for k, spoken in sessions._spoken.items() if spoken.session.id == meeting]:
            del sessions._spoken[key]
        for delegate in [*([s.delegate] if s is not None else []), *sessions._kept.get(tenancy.current_tenant(), ())]:
            mine = [t.task_id for t in (*delegate.lane.active(), *delegate.lane.get_pending()) if t.session_id == meeting]
            for task_id in mine:
                delegate.lane.cancel(task_id)
            for task_id in mine:
                await delegate.lane.wait(task_id)
        if s is not None and s.delegate.lane.has_open():       # work of an earlier conversation: the next one tells it
            sessions._kept.setdefault(tenancy.current_tenant(), []).append(s.delegate)
        closing = [job for job in sessions._jobs if job.get_name() == "client-session-close"]
        if closing:
            await asyncio.wait(closing, timeout=STOP_S)
    from app.local.turns import one

    one._all(app).pop(meeting, None)
    await _ended([run.task for name in ("summary", "tasks") if (run := pipeline.running(meeting, name)) is not None])
    meeting_bus.drop(meeting)


async def _stop(app, c: Conversation) -> None:
    from app.local.agents import records
    from app.local.agents.port import agent_runner
    from app.local.agents.store import AgentStore
    from app.local.ask.live import Answers
    from app.local.ask.work.lane import Lane
    from app.local.memory_store.noticed import Noticed
    from app.local.turns import one

    for ask in c.asks:
        await Answers.of(app).stop(ask)
    for meeting in c.meetings:
        await _stop_spoken(app, meeting)
    with contextlib.suppress(TimeoutError):         # a turn that ended a moment ago is still being put into the history
        async with asyncio.timeout(STOP_S):
            await one.settle(app)
    for work in c.works:
        await Lane.of(app).stop(work)               # False for one that had ended
    for run in c.runs:
        with contextlib.suppress(records.NotAllowed):
            if await AgentStore.for_app(app).move_run(run, records.CANCELLED) is not None:
                agent_runner(app).notify(run)
    if (kept := getattr(app.state, "record", None)) is not None:
        await kept.settle()
    for ref in (*c.threads, *c.meetings):
        await Noticed.for_app(app).let_go(ref)      # what was proposed from it and has no answer yet


# ── and the rows ─────────────────────────────────────────────────────────────


async def delete(app, *, thread: str | None = None, meeting: str | None = None) -> bool:
    """Whether it was a conversation with Vox. Idempotent. Raises ConflictError when it is going on at this machine's microphone and did not end."""
    pool = app.state.store.pool
    async with pool.connection() as conn:
        found = await _find(conn, thread, meeting)
    if found is None:
        return False
    await _stop(app, found)
    gone: dict[str, int] = {}
    async with pool.connection() as conn, conn.transaction():
        c = await _find(conn, thread, meeting) or found         # with the turn that was written while it was stopped
        await conn.execute("SELECT set_config('voxscribe.deleted_conversation', %s, true)", (",".join([*c.ledger, *c.runs]),))
        for table, which in GOES:
            gone[table] = (await conn.execute(f"DELETE FROM {table} WHERE {which}", c.params())).rowcount
    log.info("conversation: deleted spoken=%d questions=%d runs=%d works=%d rows=%d", gone["meetings"], gone["ask_runs"], gone["agent_runs"], gone["works"], sum(gone.values()))
    return True
