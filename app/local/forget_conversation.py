"""Deleting one conversation with Vox, all of it, from whichever side it is asked for.

    delete(app, thread=...)     a conversation of the chat history (ask_runs.thread_id)
    delete(app, meeting=...)    a spoken conversation (meetings.id, origin 'wake'). False for anything else, such as a recording: that is not deleted here

A spoken conversation is kept twice: as a meeting with its turns, replies and transcript, and since migration 060 as rows of the chat history. Both
belong to one conversation and go together, in one transaction. What is under way in it is stopped first, so that nothing writes it down again.

GOES, WITH and STAYS name every table that holds the identifier of a conversation, a turn or a question. tests/test_forget_conversation.py compares
them with the database: a new table with such a column has to be put into one of them.

What was learned from it goes as well (learned_from.py). That it was deleted is kept, as identifiers and a time: in deleted_conversations, and in a file
beside the database, because a backup that is restored is older than both. again() deletes what such a backup brought back, at the next start.

A log line has counts and identifiers, never a word.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.local import epoch, learned_from, meeting_bus, pipeline, tenancy
from app.local.errors import ConflictError

log = logging.getLogger("app.local.forget_conversation")

FILE = "deleted-conversations.jsonl"       # in the data folder: identifiers and times, no word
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
    ("conversation_summary", "kind = 'voice' AND conversation_id = ANY(%(meetings)s) OR kind = 'chat' AND conversation_id = ANY(%(threads)s)"),
    ("conversation_records", "kind = 'voice' AND ref = ANY(%(meetings)s) OR kind = 'chat' AND ref = ANY(%(threads)s)"),
    ("egress_log", "session_id = ANY(%(meetings)s) OR turn_id = ANY(%(turns)s) OR cause_ref = ANY(%(turns)s) OR cause_ref = ANY(%(runs)s) OR cause_ref = ANY(%(works)s)"),
    ("gate_records", f"session_id = ANY(%(ledger)s) AND {_KEPT_LEDGER}"),
    ("run_journal", "run_id::text = ANY(%(runs)s)"),
    ("run_states", "run_id::text = ANY(%(runs)s)"),
    ("proposals", "run_id::text = ANY(%(runs)s)"),
    ("agent_runs", "id::text = ANY(%(runs)s)"),
    ("ideas", "meeting_id = ANY(%(meetings)s) AND edited IS NOT TRUE"),
    ("works", "id::text = ANY(%(works)s)"),
    ("ask_runs", "thread_id::text = ANY(%(threads)s) OR turn_id = ANY(%(turns)s)"),
    ("meetings", f"id = ANY(%(meetings)s) AND origin = '{SPOKEN}'"),
)
# These go with their row of meetings or ask_runs: the database does it (ON DELETE CASCADE).
WITH = frozenset({"turns", "replies", "transcript_segments", "transcript_edits", "summaries", "tasks", "meeting_steps", "notes_blocks", "enhanced_blocks", "edit_commits",
                  "delegate_tasks", "latency_ledger", "gate_decisions", "meeting_attachments", "ask_actions"})
STAYS: dict[str, str] = {
    "memory_items": "what was learned from it goes (learned_from.py). A fact that was said elsewhere as well stays, and one that the person wrote on the Memory page",
    "forget_log": "identifiers of what was forgotten",
    "reminders": "a reminder or a timer that they set still comes",
    "commitments": "a promise that they wrote down. Only a suggestion that nobody answered goes",
    "ideas": "one that the person worked on is theirs, without the sentences it quoted. Any other goes",
    "system_health": "how the computers did at that time. It names the conversation that was open and holds nothing of it",
    "memory_events": "the log of the memory, as identifiers. The entries about what was learned from it go",
    "deleted_conversations": "that it was deleted, as identifiers, so that a restored backup does not bring it back",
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


def _file(app) -> Path:
    return Path(app.state.data_dir) / FILE


def _write_down(app, c: Conversation) -> None:
    """Before anything goes: a deletion that is cut off is finished at the next start."""
    line = json.dumps({"at": datetime.now(UTC).isoformat(timespec="seconds"), "tenant": tenancy.current_tenant(), "threads": c.threads, "meetings": c.meetings})
    with open(os.open(_file(app), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as file:
        file.write(line + "\n")
        file.flush()
        os.fsync(file.fileno())


async def again(app) -> int:
    """At a start: what was deleted, and is in the database all the same because an older backup was restored, or because the engine stopped in the
    middle, is deleted again. How many. Never raises."""
    done = 0
    try:
        lines = await asyncio.to_thread(_file(app).read_text, "utf-8") if _file(app).exists() else ""
    except OSError as exc:
        log.error("conversation: the list of deleted ones was not read error=%s", type(exc).__name__)
        return 0
    wanted: dict[str | None, dict[tuple[str, str], str]] = {}
    for line in lines.splitlines():
        with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):       # a line that was cut off
            one = json.loads(line)
            wanted.setdefault(one["tenant"], {}).update({(kind, ref): one["at"] for kind, refs in (("chat", one["threads"]), ("voice", one["meetings"])) for ref in refs})
    pool = app.state.store.pool
    there = set(await pool.provisioner.known_tenants()) if getattr(pool, "enforced", False) else {None}
    for tenant, refs in wanted.items():
        if tenant not in there:             # the trial, or somebody whose data is gone
            continue
        with tenancy.tenant_scope(tenant) if tenant else contextlib.nullcontext():
            try:
                async with pool.connection() as conn:
                    known = set(await (await conn.execute("SELECT kind, ref FROM deleted_conversations")).fetchall())
                for kind, ref in [x for x in refs if x not in known]:
                    done += await delete(app, **{"thread" if kind == "chat" else "meeting": ref}, noted=True)
                    async with pool.connection() as conn:
                        await conn.execute("INSERT INTO deleted_conversations (kind, ref, at) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (kind, ref, refs[kind, ref]))
                        await conn.commit()
            except Exception as exc:  # noqa: BLE001 - one person's trouble is not the next one's, and the engine starts all the same
                log.error("conversation: one that was deleted before is still there error=%s", type(exc).__name__)
    if done:
        log.warning("conversation: deleted again after a restored backup count=%d", done)
    return done


async def delete(app, *, thread: str | None = None, meeting: str | None = None, noted: bool = False) -> bool:
    """Whether it was a conversation with Vox. Idempotent. Raises ConflictError when it is going on at this machine's microphone and did not end.
    `noted`: the list of the deleted ones has it already."""
    pool = app.state.store.pool
    async with pool.connection() as conn:
        found = await _find(conn, thread, meeting)
    if found is None:
        return False
    if not (found.asks or found.meetings):
        return False                        # nothing of it is there
    await _stop(app, found)
    if not noted:
        await asyncio.to_thread(_write_down, app, found)
    gone: dict[str, int] = {}
    with epoch.forgetting():                # until this is over, nobody begins an answer
        learned = await _rows_go(pool, found, thread, meeting, gone)
    await _tell(app, learned)
    log.info("conversation: deleted spoken=%d questions=%d runs=%d works=%d facts=%d rows=%d", gone["meetings"], gone["ask_runs"], gone["agent_runs"], gone["works"],
             len(learned.items) if learned else 0, sum(gone.values()))
    return True


async def _tell(app, learned) -> None:
    """Whoever holds a fact that is gone lets go of it: the profile, and the conversations that are open."""
    if learned is None:
        return
    from app.local.memory_store.store import MemoryStore

    store = MemoryStore.for_app(app)
    await store._tell_open(learned)
    for item in learned.items:
        store._changed(item)


async def _rows_go(pool, found: Conversation, thread: str | None, meeting: str | None, gone: dict[str, int]):
    async with pool.connection() as conn, conn.transaction():
        c = await _find(conn, thread, meeting) or found         # with the turn that was written while it was stopped
        learned = await learned_from.remove(conn, c.sessions, c.turns)
        await conn.execute("UPDATE ideas SET evidence = '[]' WHERE meeting_id = ANY(%(meetings)s) AND edited", c.params())
        await conn.execute("SELECT set_config('voxscribe.deleted_conversation', %s, true)", (",".join([*c.ledger, *c.runs]),))
        for table, which in GOES:
            gone[table] = (await conn.execute(f"DELETE FROM {table} WHERE {which}", c.params())).rowcount
        for kind, refs in (("chat", c.threads), ("voice", c.meetings)):
            await conn.execute("INSERT INTO deleted_conversations (kind, ref) SELECT %s, unnest(%s::text[]) ON CONFLICT DO NOTHING", (kind, refs))
    return learned
