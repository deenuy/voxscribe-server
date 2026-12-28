"""What a run, a journal record, a proposal and an agent's state are, and how they may change.

Pure: no database, no clock, no engine imports beyond two digest helpers. app/local/agents/store.py
reads and writes these; everything about which change is allowed is decided here.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime

from app.local.gate_records import input_digest
from app.local.tools.spec import canonical_json

# ── runs ─────────────────────────────────────────────────────────────────────

QUEUED = "queued"
RUNNING = "running"
WAITING_APPROVAL = "waiting_approval"
PAUSED = "paused"
FINISHED = "finished"
FAILED = "failed"
CANCELLED = "cancelled"
DELIVERED = "delivered"

RUN_STATES = (QUEUED, RUNNING, WAITING_APPROVAL, PAUSED, FINISHED, FAILED, CANCELLED, DELIVERED)
OPEN_STATES = (QUEUED, RUNNING, WAITING_APPROVAL, PAUSED)
ENDED_STATES = (FINISHED, FAILED, CANCELLED)

# A run that waited or was paused goes back to the queue when another one is running meanwhile. A
# failed or cancelled run stays what it is: delivering its scripted line sets delivered_at only.
_MOVES: dict[str, frozenset[str]] = {
    QUEUED: frozenset({RUNNING, PAUSED, FAILED, CANCELLED}),
    RUNNING: frozenset({WAITING_APPROVAL, PAUSED, FINISHED, FAILED, CANCELLED}),
    WAITING_APPROVAL: frozenset({QUEUED, RUNNING, PAUSED, FAILED, CANCELLED}),
    PAUSED: frozenset({QUEUED, RUNNING, WAITING_APPROVAL, FAILED, CANCELLED}),
    FINISHED: frozenset({DELIVERED}),
    FAILED: frozenset(),
    CANCELLED: frozenset(),
    DELIVERED: frozenset(),
}

ORIGINS = ("turn", "typed", "schedule")

MAX_QUEUED = 3
MAX_WAITING_PROPOSALS = 5
PROPOSAL_TTL_HOURS = 24


class NotAllowed(Exception):
    """A change the rules refuse. `code` says which rule; there is no text of the person's in it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def can_move(state: str, to: str) -> bool:
    return to in _MOVES[state]


@dataclass(frozen=True)
class Run:
    id: str
    state: str
    origin_kind: str
    session_id: str | None
    turn_id: str | None
    request: str
    result: str | None
    current_agent: str | None
    error_code: str | None
    limit_hit: str | None
    tainted: bool
    private_read: bool
    model_calls: int
    tool_calls: int
    handoffs: int
    tokens: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    delivered_at: datetime | None


# ── agents ───────────────────────────────────────────────────────────────────

AGENT_RUNNING = "running"
AGENT_PAUSED = "paused"
AGENT_STOPPED = "stopped"
AGENT_STATES = (AGENT_RUNNING, AGENT_PAUSED, AGENT_STOPPED)


# ── the journal ──────────────────────────────────────────────────────────────

START, HANDOFF, MODEL_CALL, TOOL_CALL = "start", "handoff", "model_call", "tool_call"
MEMORY, PROPOSAL, DECISION, REVIEW = "memory", "proposal", "decision", "review"
BUDGET_STOP, DELIVERY, STATE, END = "budget_stop", "delivery", "state", "end"
JOURNAL_KINDS = (START, HANDOFF, MODEL_CALL, TOOL_CALL, MEMORY, PROPOSAL, DECISION, REVIEW,
                 BUDGET_STOP, DELIVERY, STATE, END)

# How a model call ended. A tool call's outcome is its audit row's status (app/local/tools/audit.py).
MODEL_OUTCOMES = ("ok", "failed", "timed_out")
FAILURE_OUTCOMES = ("failed", "timed_out")

_CODE_RE = re.compile(r"[a-z0-9][a-z0-9_.:\-]{0,63}")
_REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]{0,127}")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/\-]{0,127}")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Step:
    """One journal record as its writer states it. It has no place for text: a field that is not an
    identifier, a code, a digest or a number is refused here, so none reaches the table."""

    kind: str
    agent: str | None = None
    ref_kind: str | None = None
    ref_id: str | None = None
    input_digest: str | None = None
    input_chars: int | None = None
    output_digest: str | None = None
    output_chars: int | None = None
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    duration_ms: int | None = None
    outcome: str | None = None
    policy_version: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in JOURNAL_KINDS:
            raise ValueError("journal: unknown kind")
        for name, rule in (("agent", _CODE_RE), ("ref_kind", _CODE_RE), ("ref_id", _REF_RE),
                           ("outcome", _CODE_RE), ("model", _MODEL_RE), ("policy_version", _REF_RE),
                           ("input_digest", _DIGEST_RE), ("output_digest", _DIGEST_RE)):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or rule.fullmatch(value) is None):
                raise ValueError(f"journal: {name} is not a code or an identifier")
        for name in ("input_chars", "output_chars", "tokens_in", "tokens_out", "duration_ms"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise ValueError(f"journal: {name} is not a count")


STEP_FIELDS = tuple(f.name for f in fields(Step))


@dataclass(frozen=True)
class JournalRecord:
    run_id: str
    seq: int
    step: Step
    at: datetime
    prev_digest: str
    digest: str


def text_ref(run_id: str, text: str) -> tuple[str, int]:
    """(digest, length) that stand for a text in the journal. The run id salts the digest, so the
    same words in two runs give two digests."""
    return input_digest(run_id, text), len(text)


def chain_digest(run_id: str, seq: int, step: Step, at: datetime, prev_digest: str) -> str:
    body = {name: getattr(step, name) for name in STEP_FIELDS}
    body |= {"run_id": run_id, "seq": seq, "at": at.astimezone(UTC).isoformat(timespec="microseconds"),
             "prev_digest": prev_digest}
    return hashlib.sha256(canonical_json(body).encode()).hexdigest()


def link(run_id: str, seq: int, step: Step, at: datetime, prev_digest: str) -> JournalRecord:
    return JournalRecord(run_id, seq, step, at, prev_digest,
                         chain_digest(run_id, seq, step, at, prev_digest))


def first_bad_seq(records: Iterable[JournalRecord]) -> int | None:
    """The place where a run's chain breaks, or None when it is whole. Records come in order. An
    empty journal is broken at 1: every run has a start record."""
    prev, seq = "", 0
    for record in records:
        seq += 1
        if (record.seq != seq or record.prev_digest != prev
                or record.digest != chain_digest(record.run_id, record.seq, record.step, record.at, prev)):
            return seq
        prev = record.digest
    return None if seq else 1


# ── proposals ────────────────────────────────────────────────────────────────

BY_APP, BY_TURN, BY_ENGINE = "app", "turn", "engine"      # who decided a proposal

WAITING = "waiting"
APPROVED = "approved"
DECLINED = "declined"
EXPIRED = "expired"
EXECUTED = "executed"
VOID = "void"
PROPOSAL_STATES = (WAITING, APPROVED, DECLINED, EXPIRED, EXECUTED, VOID)

PASSED, BLOCKED = "passed", "blocked"

MISMATCH_CODE = "approval_mismatch"
USED_CODE = "approval_used"
EXPIRED_CODE = "approval_expired"
VOID_CODE = "approval_void"
_CLOSED_CODES = {APPROVED: USED_CODE, EXECUTED: USED_CODE, DECLINED: USED_CODE,
                 EXPIRED: EXPIRED_CODE, VOID: VOID_CODE}


@dataclass(frozen=True)
class Proposal:
    id: str
    run_id: str
    agent: str
    tool: str
    tool_version: str
    side_effect: str
    confirm: str
    args: dict
    args_digest: str
    read_back: str
    state: str
    reviewer_verdict: str
    reviewer_note: str | None
    tainted: bool
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None
    decided_by: str | None
    decided_session: str | None     # the conversation and the turn, when a spoken answer decided
    decided_turn: str | None
    used_at: datetime | None
    tool_call_id: str | None


def decision_refusal(proposal: Proposal, now: datetime, *, tool_version: str | None,
                     args_digest: str | None = None) -> str | None:
    """Why a yes to `proposal` is refused, or None. `tool_version` is the version of the record in
    force now, None when the tool is gone or was withdrawn; `args_digest` is what the person was
    shown."""
    if proposal.state != WAITING:
        return _CLOSED_CODES[proposal.state]
    if now >= proposal.expires_at:
        return EXPIRED_CODE
    if tool_version != proposal.tool_version:
        return VOID_CODE
    if args_digest != proposal.args_digest:
        return MISMATCH_CODE
    return None


# ── figures (VOX-CTL-003, VOX-CTL-004) ───────────────────────────────────────
#
# Each is a count over stored rows:
#   an agent's runs        the runs whose journal has a record of that agent
#   an agent's tool calls  the audit rows (tool_calls) its journal records refer to, by their status
#   an agent's failures    those of its tool calls and model calls that failed or timed out
#   an agent's times       its model calls' durations: the median and the 95th percentile
# The totals count the whole tenant: every run, and every tool call, those of voice turns (which are
# no agent's) included. So a total can be more than the sum of the agents.


@dataclass
class Activity:
    current_run_id: str | None = None
    last_active_at: datetime | None = None
    runs: int = 0
    tool_calls: int = 0
    failures: int = 0


@dataclass
class Figures:
    runs_by_state: dict[str, int] = field(default_factory=dict)
    tool_calls_by_status: dict[str, int] = field(default_factory=dict)
    failures: int = 0
    p50_ms: int | None = None
    p95_ms: int | None = None


@dataclass
class Dashboard:
    agents: dict[str, Figures]
    totals: Figures
    waiting_approvals: int
    active_run_id: str | None
