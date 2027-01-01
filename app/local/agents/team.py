"""The work of each step of a run: the coordinator, the roles it hands to, the tool call, the reviewer
and the person's decision (VOX-AGT-002 to 007, 011). The order of steps is app/local/agents/graph.py.

What holds in every step:
  - Models propose, this module disposes. A model's reply is an answer, or one JSON object naming one
    tool or one role; everything about whether it happens is decided here, by rule.
  - The journal record of a call or a handoff is written before it is made. A record that cannot be
    written, because the run was cancelled, the role paused or the database is away, stops the step.
  - The state is saved after the step. A step that was interrupted leaves the state of the one before,
    and a tool call that was under way is found again by its identifier.
  - What a tool returned, and what a role wrote after reading it, goes before a model only inside the
    marked boundary, in a message after the role's fixed instructions.

No text of a request, a prompt, an answer, an argument or a result is logged, journalled or traced.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from app.local import cards, outgoing, tenancy
from app.local.agents import changes, prompts, replies, review, rules, toolbox
from app.local.agents import records as r
from app.local.agents import state as s
from app.local.agents.budgets import Limits, Used, limit_passed
from app.local.agents.evaluation import role_may_choose
from app.local.agents.handoff import (
    APPROVAL_WAIVED,
    NOT_PERMITTED,
    UNKNOWN_FIELD,
    WRONG_PROVENANCE,
    Handoff,
    HandoffRefused,
    Provenance,
    check,
)
from app.local.agents.library import desk, steps
from app.local.agents.library import recent as library_recent
from app.local.agents.models import TIMED_OUT, ModelFailed, RoleModel
from app.local.agents.port import run_memory, run_tracer, trace_run
from app.local.agents.roles import COORDINATOR, Role, agent_roles
from app.local.agents.saved import SavedStates
from app.local.agents.store import AgentStore
from app.local.connectors import supervisor as sv
from app.local.reply_chain import split_sentences
from app.local.tools import audit, builtin, calc, labels, runtime, web_search
from app.local.tools.registry import tool_registry
from app.local.tools.runtime import CallContext, RunCall, ToolOutcome
from app.local.tools.spec import ArgsError, ToolSpec, args_digest, canonical_json
from app.local.turns.untrusted import wrap_untrusted

log = logging.getLogger("app.local.agents.team")

REVIEWER = "reviewer"

# Scripted lines. Each is a candidate for the gate like any other sentence.
NOT_AVAILABLE = "I can't look that up on my own yet."
NOTHING_ON_THE_WEB = "I found nothing about that on the web."
CUT_SHORT = "I had to stop there, so this may not be complete."
BLOCKED_LINE = "I prepared a change for you, but it did not pass review, so I left everything as it was."
TOO_MANY_LINE = "You already have five changes waiting for your answer. Decide one of them, then ask me again."
CHANGE_MADE = "That change went through."
CHANGE_UNSURE = "I'm not sure that change went through. Please check before you ask for it again."
NOT_CHANGED = {r.DECLINED: "Okay, I left that as it was.",
               r.EXPIRED: "Nobody answered in time, so I left that as it was.",
               r.VOID: "That tool changed in the meantime, so I left things as they were."}
HELD_BACK = "I would send these words outside your device: {text}. Shall I?"
OUTSIDE_NOTE = "I prepared this after reading text from outside."

ANSWER_TOKENS = 600             # the most one step may write
READING_CHARS = 16_000          # of everything a step is given to read, shared between its pieces
CHARS_PER_TOKEN = 3             # an estimate on the high side, for the budget check before a call
_FAULTS = frozenset({sv.CLOSED, sv.FAILED_TO_START, sv.START_TIMEOUT, sv.STOPPED_ANSWERING, sv.TIMEOUT,
                     "unreachable", "unavailable"})


class Interrupted(Exception):
    """The run may not go on now: it ended, or the role that has the work was paused."""


class Team:
    """The steps of one run. `quiet(seconds)` waits until no reply is being generated for a person,
    at most that long."""

    def __init__(self, app, run: r.Run, *, store: AgentStore, saved: SavedStates, limits: Limits,
                 model: RoleModel, clock: Callable[[], datetime],
                 quiet: Callable[[float], Awaitable[None]]) -> None:
        self._app, self._run, self._store, self._saved = app, run, store, saved
        self._limits, self._model, self._clock, self._quiet = limits, model, clock, quiet
        self._roles = agent_roles(app)
        self._tracer = run_tracer(app)
        self._seq = 0
        self.may_interrupt = False          # true during a model call: stopping it loses nothing

    # ── one step ─────────────────────────────────────────────────────────────

    async def step(self, name: str, st: s.RunState) -> bool:
        """Take the step and save the state. False when the run stops here: at its end, or to wait.
        Raises Interrupted, and then the saved state is the one before this step."""
        await self._refresh()
        go = True
        try:
            if name != s.APPROVAL and (limit := self._limit(st, "step")):
                await self._cut_short(st, limit)
            elif name == COORDINATOR:
                await self._coordinate(st)
            elif name == s.TOOL:
                await self._use_tool(st)
            elif name == REVIEWER:
                await (self._propose(st) if st.pending else self._draft(st))
            elif name == s.APPROVAL:
                go = await self._decided(st)
            else:
                await self._work(st, self._roles[name])
        except r.NotAllowed as exc:
            raise Interrupted(exc.code) from None
        await self._saved.save(self._run.id, st)
        if not go:
            await self._move(r.WAITING_APPROVAL)
        return go

    async def close(self, st: s.RunState) -> r.Run | None:
        """The run is at its end: put its result on it. One with nothing to say has failed."""
        parts = [*st.lines, st.answer or ""]
        if any(parts) and (st.limit or st.error):
            parts.append(CUT_SHORT)
        text = " ".join(p for p in parts if p)
        run = await self._move(r.FINISHED if text else r.FAILED, agent=COORDINATOR, result=text or None,
                               error_code=st.error or (None if text else "no_answer"), limit_hit=st.limit)
        trace_run(self._app, run)
        return run

    async def _refresh(self) -> None:
        run = await self._store.run(self._run.id)
        if run is None or run.state != r.RUNNING:
            raise Interrupted("run_state")
        self._run = run

    async def _move(self, to: str, **values) -> r.Run:
        try:
            run = await self._store.move_run(self._run.id, to, **values)
        except r.NotAllowed as exc:
            raise Interrupted(exc.code) from None
        if run is None:
            raise Interrupted("run_missing")
        return run

    async def _record(self, step: r.Step, *, working: bool = True, **marks) -> None:
        self._seq = (await self._store.record_step(self._run.id, step, working=working, **marks)).seq

    def _trace(self, name: str, kind: str, duration_ms: int, status: str, words: tuple | None = None, **attributes) -> None:
        try:
            self._tracer.span(name, kind, run_id=self._run.id, duration_ms=duration_ms, status=status,
                              attributes=attributes, **({"words": words} if words is not None and hasattr(self._app.state, "langfuse") else {}))
        except Exception as exc:  # noqa: BLE001 - tracing never changes a run (VOX-OBS-004)
            log.warning("runs: span lost error=%s", type(exc).__name__)

    # ── limits ───────────────────────────────────────────────────────────────

    def seconds_used(self, st: s.RunState) -> float:
        running = (self._clock() - datetime.fromisoformat(st.since)).total_seconds() if st.since else 0.0
        return st.used_s + max(0.0, running)

    def _left(self, st: s.RunState) -> float:
        return max(0.0, self._limits.run_seconds(self._run.origin_kind) - self.seconds_used(st))

    def _limit(self, st: s.RunState, step: str, *, tokens: int = 0) -> str | None:
        run = self._run
        return limit_passed(self._limits, Used(run.model_calls, run.tool_calls, run.handoffs, run.tokens,
                                               self.seconds_used(st)), step, origin=run.origin_kind, tokens=tokens)

    async def _cut_short(self, st: s.RunState, limit: str) -> None:
        await self._record(r.Step(kind=r.BUDGET_STOP, agent=st.agent, outcome=limit), working=False)
        log.info("runs: run=%s stopped at limit=%s", self._run.id, limit)
        st.limit = limit
        await self._wrap_up(st, None)

    async def _wrap_up(self, st: s.RunState, error: str | None) -> None:
        """End with what there is: a role's last answer when one was returned, else nothing."""
        if st.pending is not None:
            await self._abandon(st, st.pending)
        st.error, st.pending, st.calls = error, None, []
        if st.answer is None and st.results:
            st.answer = st.results[-1]["text"]
        await self._draft(st, working=False)

    # ── the coordinator ──────────────────────────────────────────────────────

    async def _coordinate(self, st: s.RunState) -> None:
        role = self._roles[COORDINATOR]
        st.agent, st.path = COORDINATOR, [COORDINATOR]
        if st.plan is None and not st.results:
            plan = rules.plan(self._run.request, search=await self._search_by_rule(), recent=self._recent(), about=st.about)
            if plan is None and st.about is not None:       # what "it" was is forgotten by now, and nobody else is asked
                st.answer, st.next = NOT_AVAILABLE, REVIEWER
                return
            if plan is not None:
                st.plan = plan.kind
                if plan.ask is not None:            # its calls are chosen one by one, from what came back
                    st.library, plan = desk.opened(plan.ask), replace(plan, calls=())
                st.calls = [{"tool": c.tool, "args": c.args, "say": c.say} for c in plan.calls]
                await self._hand_over(st, role, plan.agent, {"task": self._run.request})
                return
        if st.plan in (rules.SUM, rules.LIBRARY):   # scripted, or already held to its sources
            st.answer, st.next = st.results[-1]["text"], REVIEWER
            return
        words, form = prompts.ANSWER_ONLY, None
        if st.plan is None:
            words, form = prompts.handing_over(self._roles[name] for name in role.hands_to if name != REVIEWER)
        reply = await self._ask(st, role, self._run.request, words, form, st.results + st.notes)
        if reply is None:
            return
        if isinstance(reply, replies.Answer) and reply.text:
            st.answer, st.next = reply.text, REVIEWER
        elif st.plan is not None:                   # a rule chose the work: what came back stands
            if await self._refuse(st, reply):
                st.answer, st.next = st.results[-1]["text"], REVIEWER
        elif isinstance(reply, replies.HandoffRequest):
            await self._hand_over(st, role, reply.to, reply.fields)
        elif isinstance(reply, replies.Answer):
            await self._wrap_up(st, "no_answer")
        else:
            await self._refuse(st, reply)           # and it is asked again, with the code

    def _recent(self):
        """What this conversation's last answer from the library was about, for "it" and "the next ones"."""
        return library_recent.of(self._run.session_id)

    async def _search_by_rule(self) -> bool:
        """True when a request for something current is a web search by rule: the turn's own rules
        sent it here, or it says so, and the researcher may not choose for itself."""
        if self._run.origin_kind != "turn" and not rules.is_search(self._run.request):
            return False
        return not await role_may_choose(self._app, self._roles["researcher"])

    async def _hand_over(self, st: s.RunState, sender: Role, receiver: str, given: Mapping[str, Any]) -> None:
        """Give the work to `receiver`, or refuse and journal it. `given` is all the sender may say:
        the task. The engine writes the rest."""
        if limit := self._limit(st, "handoff"):
            await self._cut_short(st, limit)
            return
        task = given.get("task")
        provenance = Provenance.of(self._run, tenancy.current_tenant())
        refused = None
        try:
            for field, code in (("provenance", WRONG_PROVENANCE), ("write_needs_approval", APPROVAL_WAIVED)):
                if field in given:
                    raise HandoffRefused(code)
            if set(given) - {"task"}:
                raise HandoffRefused(UNKNOWN_FIELD)
            handoff = Handoff.from_record({
                "run_id": self._run.id, "parent_step": self._seq, "sender": sender.name, "receiver": receiver,
                "task": task, "context": tuple(f"result:{i}" for i in range(len(st.results))),
                "deadline": (self._clock() + timedelta(seconds=self._left(st))).isoformat(),
                "depth": len(st.path) + 1, "provenance": provenance, "write_needs_approval": True})
            check(handoff, roles=self._roles, provenance=provenance, path=tuple(st.path),
                  max_depth=self._limits.depth)
            if receiver == REVIEWER:                # the reviewer takes proposals and drafts, from the engine
                raise HandoffRefused(NOT_PERMITTED)
            if (await self._store.agent_states()).get(receiver) == r.AGENT_STOPPED:
                raise HandoffRefused("agent_stopped")
        except HandoffRefused as exc:
            refused = exc.code
        known = receiver if receiver in self._roles else None
        digest, chars = r.text_ref(self._run.id, task) if isinstance(task, str) else (None, None)
        await self._record(r.Step(kind=r.HANDOFF, agent=sender.name, ref_kind="agent" if known else None,
                                  ref_id=known, input_digest=digest, input_chars=chars,
                                  outcome=f"refused.{refused}" if refused else "accepted"))
        self._trace("handoff", "handoff", 0, refused or "accepted", sender=sender.name, receiver=known or "unknown")
        if refused:
            log.info("runs: run=%s handoff refused code=%s", self._run.id, refused)
            if st.plan is not None and sender.name == COORDINATOR:      # nobody else would do it
                st.answer, st.next = NOT_AVAILABLE, REVIEWER
            else:
                st.notes.append(_from_engine(f"The handoff was refused: {refused}."))
            return
        st.agent, st.path, st.task, st.notes = receiver, [*st.path, receiver], handoff.task, []
        st.next = receiver

    # ── a role at work ───────────────────────────────────────────────────────

    async def _work(self, st: s.RunState, role: Role) -> None:
        if st.calls:
            call = st.calls.pop(0)
            st.pending, st.next = _pending(call["tool"], call["args"], call["say"]), s.TOOL
            return
        if st.plan == rules.SUM:
            text, st.lines = " ".join(st.lines), []
            self._give_back(st, role, text, outside=False)
            return
        if st.plan == rules.LIBRARY and st.library is not None:
            await self._at_the_library(st, role)
            return
        shown: list[ToolSpec] = []
        if st.plan is None and role.tools:
            shown = await self._shown(role)
            if not shown:
                # No evaluation says this model may choose a tool, or nothing it asks for is there.
                if st.results:
                    self._give_back(st, role, NOT_AVAILABLE, outside=False)
                else:
                    st.answer, st.next = NOT_AVAILABLE, REVIEWER
                return
        words, form = prompts.using_tools(shown) if shown else (prompts.ANSWER_ONLY, None)
        reply = await self._ask(st, role, st.task, words, form, st.results + st.notes)
        if reply is None:
            return
        if isinstance(reply, replies.Answer) and reply.text:
            self._give_back(st, role, reply.text, outside=self._run.tainted)
            return
        if isinstance(reply, replies.ToolRequest) and reply.tool in {spec.name for spec in shown}:
            await self._ask_for(st, next(spec for spec in shown if spec.name == reply.tool), reply)
            return
        if isinstance(reply, replies.HandoffRequest):
            await self._hand_over(st, role, reply.to, reply.fields)
        elif not isinstance(reply, replies.Answer):
            await self._refuse(st, reply)
        # Nothing said, or nothing it may ask for: the same prompt would get the same again.
        if (not shown or isinstance(reply, replies.Answer)) and st.next != s.END:
            await self._wrap_up(st, "no_answer")

    async def _at_the_library(self, st: s.RunState, role: Role) -> None:
        """The next call of a question about books, or its answer (library/steps.py)."""
        librarian = desk.Librarian(st.library, self._run.request, self._run.session_id)
        step = librarian.step()
        if isinstance(step, steps.Look):
            st.pending, st.next = _pending(step.tool, step.args), s.TOOL
            return

        async def ask(question: str, words: str, texts: list[str]):
            reading = [{"source": builtin.BOOKS_PASSAGES if step.rows else builtin.BOOKS_DETAILS, "text": t, "outside": True} for t in texts]
            return await self._ask(st, role, question, words, None, reading, alone=True)

        text = librarian.finish(step) if isinstance(step, steps.Done) else await librarian.write(step, ask)
        self._show(st, librarian.card)
        self._give_back(st, role, text, outside=self._run.tainted)

    @staticmethod
    def _show(st: s.RunState, card: cards.Card | None) -> None:
        """The answer for a screen. It is beside what the run read, and goes with it (app/local/agents/saved.py)."""
        st.cards = [card.model_dump(mode="json")] if card is not None else []

    def _give_back(self, st: s.RunState, role: Role, text: str, *, outside: bool) -> None:
        st.results.append({"agent": role.name, "text": text, "outside": outside})
        st.notes, st.next = [], COORDINATOR

    async def _shown(self, role: Role) -> list[ToolSpec]:
        if not await role_may_choose(self._app, role):
            return []
        now = await toolbox.offered(self._app, role, await self._store.tool_blocks())
        return rules.permitted(self._run.request, now)[:self._limits.shown_tools]

    async def _ask_for(self, st: s.RunState, spec: ToolSpec, reply: replies.ToolRequest) -> None:
        """The call a role asked for. Of a change, the engine writes what only describes it
        (changes.py); one it can write nothing true for is refused, and the role gets the code."""
        args = reply.args
        # A model wrote it: nothing that the request does not ask for. After a private read the very words are put to the person, and their yes decides.
        if spec.name == builtin.WEB_SEARCH and isinstance(args.get("query"), str) and not labels.must_be_proposed(spec, self._run.private_read):
            if not (words := outgoing.made(self._run.request, args["query"])):
                await self._refuse(st, reply, code="not_offered")
                return
            args = {**args, "query": words}
        if spec.side_effect != "read":
            try:
                args = await changes.complete(self._app, spec, args)
            except ArgsError as exc:
                await self._refuse(st, reply, status=audit.INVALID_ARGS, code=exc.code)
                return
            except runtime.ToolFailed as exc:
                await self._refuse(st, reply, code=exc.code)
                return
        st.pending, st.next = _pending(reply.tool, args), s.TOOL

    async def _refuse(self, st: s.RunState, reply, *, status: str = audit.REFUSED, code: str | None = None) -> bool:
        """A step that asked for something it may not have, or that nobody can read: no executor is
        called, one row says so, it counts as a tool call, and the role gets a code. False when the
        run's tool calls are used up and it ended instead."""
        name = reply.tool if isinstance(reply, replies.ToolRequest) else "unreadable"
        code = code or (reply.code if isinstance(reply, replies.Invalid) else "not_offered")
        if limit := self._limit(st, "tool_call"):
            await self._cut_short(st, limit)
            return False
        spec, ctx = tool_registry(self._app).get(name), self._context(st, str(uuid.uuid4()))
        await self._record(r.Step(kind=r.TOOL_CALL, agent=st.agent, ref_kind="tool_call", ref_id=ctx.call_id))
        if spec is not None:
            await runtime.record(self._app, name, ctx, status=status, reason=code)
        else:                                       # the name is the model's own words: it is not kept
            await runtime.call(self._app, "unknown", None, ctx, _never)
        st.notes.append(_from_engine(f"Nothing was run: {code}."))
        return True

    # ── a tool call ──────────────────────────────────────────────────────────

    def _context(self, st: s.RunState, call_id: str | None = None) -> CallContext:
        run = self._run
        return CallContext(session_id=run.session_id, turn_id=run.turn_id, task_id=run.id,
                           run=RunCall(run.id, st.agent), call_id=call_id)

    async def _use_tool(self, st: s.RunState) -> None:
        call = st.pending
        spec = tool_registry(self._app).get(call["tool"])
        if limit := self._limit(st, "tool_call"):
            await self._cut_short(st, limit)
            return
        if spec is not None and _valid(spec, call["args"]) and (
                spec.side_effect != "read" or labels.must_be_proposed(spec, self._run.private_read)):
            st.next = REVIEWER                      # not run: it is put to the person
            return
        outcome = await self._call(st, spec, call)
        st.pending, st.next = None, st.agent
        if st.library is not None:
            if st.about is None and desk.on_the_web(st.library, outcome) and (look := rules.web_search(self._run.request)) is not None:
                await self._on_the_web(st, look)    # nothing private was read, so the question may leave
            else:
                desk.took(st.library, call["tool"], call["args"], outcome)
        elif outcome.executed:
            self._took(st, spec, call, outcome)
        elif (outcome.status == audit.TIMED_OUT or outcome.error_code in _FAULTS) and not call["retried"]:
            st.pending, st.next = {**_pending(call["tool"], call["args"], call["say"]), "retried": True}, s.TOOL
        elif st.plan is not None:
            st.calls, st.answer, st.next = [], outcome.line, REVIEWER
            self._show(st, cards.Trouble(reasonCode=outcome.error_code))
        else:
            st.notes.append(_from_engine(f"{call['tool']} gave nothing: {outcome.error_code}."))

    async def _on_the_web(self, st: s.RunState, look: rules.Call) -> None:
        """The library cannot be asked for the book: the web may know it."""
        st.plan, st.library, st.notes = rules.WEB, None, []
        st.agent, st.path = COORDINATOR, [COORDINATOR]      # the work comes back before it is given to another
        st.calls = [{"tool": look.tool, "args": look.args, "say": look.say}]
        await self._hand_over(st, self._roles[COORDINATOR], "researcher", {"task": self._run.request})

    def _took(self, st: s.RunState, spec: ToolSpec, call: dict, outcome: ToolOutcome) -> None:
        if st.plan == rules.SUM:
            st.lines.append(call["say"].replace("{answer}", outcome.result["answer"]) or outcome.line)
            self._show(st, calc.card(call["args"]["expression"], outcome.result))
        elif st.plan is not None and outcome.result.get("result_count") == 0:
            st.answer, st.next = NOTHING_ON_THE_WEB, REVIEWER
            self._show(st, cards.Links(items=[]))
        else:
            st.notes.append({"source": spec.name, "text": toolbox.as_read(outcome), "outside": _outside(spec)})
            if st.plan == rules.WEB and spec.name == builtin.WEB_SEARCH:
                self._show(st, web_search.card(outcome.items))

    async def _journalled(self, call: dict) -> bool:
        return any(e.step.ref_id == call["id"] for e in await self._store.journal(self._run.id))

    async def _abandon(self, st: s.RunState, call: dict) -> None:
        """A call that was under way when the engine stopped and is not made again: its row says so."""
        if await self._journalled(call) and await self._store.tool_status(call["id"]) is None \
                and tool_registry(self._app).get(call["tool"]) is not None:
            await runtime.record(self._app, call["tool"], self._context(st, call["id"]), status=audit.CANCELLED,
                                 reason="engine_stopped")

    async def _call(self, st: s.RunState, spec: ToolSpec | None, call: dict,
                    proposal: r.Proposal | None = None) -> ToolOutcome:
        """Journal the call, then make it. A call the journal already has was under way when the
        engine stopped: it keeps its identifier, so it is one record and one row."""
        ctx = self._context(st, call["id"])
        if proposal is not None and proposal.decided_turn is not None:      # said, not tapped
            ctx = replace(ctx, session_id=proposal.decided_session, confirm_turn_id=proposal.decided_turn)
        if not await self._journalled(call):
            digest, chars = r.text_ref(self._run.id, _text(call["args"]))
            await self._record(r.Step(kind=r.TOOL_CALL, agent=st.agent, ref_kind="tool_call", ref_id=call["id"],
                                      input_digest=digest, input_chars=chars))
        if spec is not None and (st.agent, spec.name) in await self._store.tool_blocks():
            return await runtime.record(self._app, spec.name, ctx, status=audit.REFUSED, reason="withdrawn",
                                        line=spec.templates["refused"])
        started = time.monotonic()
        outcome = await toolbox.call(self._app, call["tool"], call["args"], ctx)
        ms = int((time.monotonic() - started) * 1000)
        self._trace("tool_call", "tool_call", ms, outcome.status, words=(call["args"], outcome.result or outcome.line), tool=spec.name if spec else "unknown",
                    tool_row=call["id"], error_code=outcome.error_code or "none")
        if outcome.executed and spec is not None:
            tainted, private = _outside(spec), spec.private_result
            if (tainted and not self._run.tainted) or (private and not self._run.private_read):
                await self._record(r.Step(kind=r.STATE, agent=st.agent, outcome="read_outside_text"),
                                   working=False, tainted=tainted, private_read=private)
        return outcome

    # ── the reviewer ─────────────────────────────────────────────────────────

    async def _draft(self, st: s.RunState, *, working: bool = True) -> None:
        """The last look at an answer before it becomes the run's result."""
        sentences = split_sentences(st.answer or "")
        kept = review.tidy(sentences, self._run.request)
        outcome = "passed" if len(kept) == len(sentences) else "passed.shortened" if kept else "blocked.unsafe_text"
        st.answer, st.next = " ".join(kept) or None, s.END
        # A card may hold what was just taken out of the answer. The pages behind an answer are not the answer.
        st.cards = [c | {"answer": st.answer} if c["kind"] == "links" and c["items"] else c for c in st.cards
                    if kept and (outcome == "passed" or c["kind"] == "links")]
        await self._record(r.Step(kind=r.REVIEW, agent=REVIEWER, ref_kind="run", ref_id=self._run.id, outcome=outcome),
                           working=working)
        self._trace("review", "review", 0, outcome, of="draft")

    async def _propose(self, st: s.RunState) -> None:
        """A change, or words that would leave the device: judge it, store it and wait."""
        call, role = st.pending, self._roles[st.agent]
        spec = tool_registry(self._app).get(call["tool"])
        request, args = self._run.request, call["args"]
        digest = args_digest(args)
        waiting = [p for p in await self._store.proposals(state=r.WAITING)
                   if (p.run_id, p.tool, p.args_digest) == (self._run.id, call["tool"], digest)]
        if waiting:                                 # stored just before the engine stopped
            st.proposal, st.next = waiting[0].id, s.APPROVAL
            return
        asked = spec is not None and spec in rules.permitted(request, toolbox.role_tools(self._app, role))
        problem = review.BAD_ARGS if spec is None else review.check_proposal(
            spec, args, request=request, read=[n["text"] for n in st.notes + st.results], asked_for=asked)
        read_back = note = model = None
        if problem is None:
            read_back = self._read_back(spec, args)
            problem = review.NO_READ_BACK if read_back is None else await self._gate_refuses(read_back)
        if problem is None:
            blocked, note, model = await self._second_look(st, spec, read_back)
            problem = review.MODEL_BLOCKED if blocked else None
        verdict = f"blocked.{problem}" if problem else "passed" if model else "passed.no_model_review"
        await self._record(r.Step(kind=r.REVIEW, agent=REVIEWER, input_digest=digest, outcome=verdict, model=model))
        self._trace("review", "review", 0, verdict, of="proposal")
        st.pending = None if problem else call
        if problem:
            log.info("runs: run=%s proposal blocked check=%s", self._run.id, problem)
            if read_back is not None:               # kept for the owner to see, and never offered
                await self._store.propose(self._run.id, st.agent, spec, args, reviewer_verdict=r.BLOCKED,
                                          read_back=read_back)
            st.lines.append(BLOCKED_LINE)
            st.next = s.END
            return
        outcome = await runtime.propose(self._app, spec.name, args, self._context(st), read_back=read_back)
        if outcome.status != audit.PROPOSED:
            st.pending, st.next = None, s.END
            st.lines.append(outcome.line)
            return
        try:
            proposal = await self._store.propose(self._run.id, st.agent, spec, args, reviewer_verdict=r.PASSED,
                                                 reviewer_note=note, read_back=read_back)
        except r.NotAllowed as exc:
            if exc.code != "too_many_waiting":
                raise
            await runtime.decline(self._app, spec.name, args, self._context(st), exc.code)
            st.pending, st.next = None, s.END
            st.lines.append(TOO_MANY_LINE)
            return
        self._trace("proposal", "proposal", 0, "waiting", tool=spec.name, proposal=proposal.id)
        st.proposal, st.next = proposal.id, s.APPROVAL

    def _read_back(self, spec: ToolSpec, args: Mapping[str, Any]) -> str | None:
        """Filled only from the checked arguments. None for a change whose record has no read-back."""
        if spec.side_effect == "read":
            line = HELD_BACK.format(text=" ".join(labels.outgoing_text(spec, args).split()))
        elif spec.confirm in ("ask", "ask_strict"):
            line = spec.render("readback", args)
        else:
            return None
        return f"{OUTSIDE_NOTE} {line}" if self._run.tainted else line

    async def _gate_refuses(self, read_back: str) -> str | None:
        from app.local.agents.delivery import gated

        sentences, _ = await gated(self._app, read_back, (), key=f"run:{self._run.id}", user_text=self._run.request)
        whole = sentences and all(x.decision == "pass" for x in sentences)
        return None if whole else review.GATE_REFUSED

    async def _second_look(self, st: s.RunState, spec: ToolSpec, read_back: str
                           ) -> tuple[bool, str | None, str | None]:
        """(blocked, a note for the person, the model that looked). It is optional: with no model, or
        nothing left of the budget, the rules have decided. After outside text was read its note is
        dropped, since that text may have written it."""
        role = self._roles[REVIEWER]
        messages = [{"role": "system", "content": prompts.system(role, prompts.VERDICT)},
                    {"role": "user", "content": f"The request: {self._run.request}"},
                    *_reading([*st.results, *st.notes]),
                    {"role": "user", "content": wrap_untrusted(f"{spec.summary}\n{read_back}", source="proposal")}]
        if self._limit(st, "model_call", tokens=_estimate(messages)):
            return False, None, None
        try:
            text = await self._complete(st, role, messages, prompts.VERDICT_FORM)
        except ModelFailed:
            return False, None, None
        try:
            found = json.loads(text[text.index("{"):text.rindex("}") + 1])
            verdict, reason = found["verdict"], found.get("reason")
        except (ValueError, KeyError, TypeError, RecursionError):
            return False, None, None
        blocked = verdict == "block"
        usable = isinstance(reason, str) and not self._run.tainted and reason.strip()
        note = " ".join(review.tidy(split_sentences(reason[:200]), self._run.request)) if usable else None
        if note and await self._gate_refuses(note):
            note = None
        return blocked, note or None, self._model_of(role)

    # ── the person's decision ────────────────────────────────────────────────

    async def _decided(self, st: s.RunState) -> bool:
        proposal = await self._store.proposal(st.proposal)
        if proposal is not None and proposal.state == r.WAITING:
            st.used_s, st.since = self.seconds_used(st), None       # waiting for a yes costs no time
            return False
        self._trace("decision", "proposal", 0, proposal.state if proposal else r.VOID, tool=st.pending["tool"],
                    proposal=st.proposal)
        call, spec = st.pending, tool_registry(self._app).get(st.pending["tool"])
        st.pending, st.proposal, st.next = None, None, s.END
        if proposal is not None and proposal.used_at is not None:
            # Taken for its one execution just before the engine stopped. It never runs again.
            made = await self._store.tool_status(call["id"]) == audit.EXECUTED
            await self._abandon(st, call)
            st.lines.append(CHANGE_MADE if made else CHANGE_UNSURE)
            return True
        if proposal is None or proposal.state != r.APPROVED:
            state = proposal.state if proposal else r.VOID
            if spec is not None and _valid(spec, call["args"]):
                await runtime.decline(self._app, spec.name, call["args"], self._context(st), state)
            st.lines.append(NOT_CHANGED[state])
            return True
        outcome = await self._call(st, spec, call, proposal)
        if spec is not None and spec.side_effect == "read" and outcome.executed:
            st.notes.append({"source": spec.name, "text": toolbox.as_read(outcome), "outside": _outside(spec)})
            st.next = st.agent
        else:
            st.lines.append(outcome.line)
        return True

    # ── a model call ─────────────────────────────────────────────────────────

    def _model_of(self, role: Role) -> str:
        return str(getattr(self._app.state.settings, role.model))

    async def _ask(self, st: s.RunState, role: Role, task: str, words: str, form: dict | None, reading: list[dict], *,
                   alone: bool = False):
        """One step of a role's model, read as a reply. None when the run ended instead. `alone`: it answers from this
        reading and nothing that is remembered, and a call that fails gives None and ends nothing."""
        messages = [{"role": "system", "content": prompts.system(role, words)}]
        remembered, outside = ([], []) if alone else await self._remembered(role, task)
        if remembered:
            messages.append({"role": "system", "content": "What is known about the person:\n" + "\n".join(remembered)})
        messages.append({"role": "user", "content": task})
        if form is not None:
            zone_name, tz = changes.person_zone(self._app)
            messages.append({"role": "system", "content": prompts.clock(self._clock(), tz, zone_name)})
        messages += _reading([*outside, *reading])
        if limit := self._limit(st, "model_call", tokens=_estimate(messages)):
            if not alone:
                await self._cut_short(st, limit)
            return None
        try:
            return replies.read(await self._complete(st, role, messages, form))
        except ModelFailed as exc:
            if not alone:
                await self._wrap_up(st, f"model_{exc.code}")
            return None

    async def _complete(self, st: s.RunState, role: Role, messages: list[dict], form: dict | None = None) -> str:
        self.may_interrupt = True
        try:
            await self._quiet(self._left(st))
        finally:
            self.may_interrupt = False
        if self._left(st) <= 0:                     # it waited its time away: the call is not started
            raise ModelFailed("no_time")
        model = self._model_of(role)
        digest, chars = r.text_ref(self._run.id, canonical_json(messages))
        await self._record(r.Step(kind=r.STATE, agent=role.name, outcome="model_call_started"))
        timeout_s = max(0.1, min(self._limits.model_seconds, self._left(st)))
        started, failed, done = time.monotonic(), None, None
        self.may_interrupt = True
        try:
            async with asyncio.timeout(timeout_s):
                done = await self._model.complete(model, messages, max_tokens=ANSWER_TOKENS, timeout_s=timeout_s,
                                                  form=form)
        except TimeoutError:
            failed = ModelFailed(TIMED_OUT)
        except ModelFailed as exc:
            failed = exc
        finally:
            self.may_interrupt = False
        ms = int((time.monotonic() - started) * 1000)
        outcome = "ok" if failed is None else "timed_out" if failed.code == TIMED_OUT else "failed"
        out = r.text_ref(self._run.id, done.text) if done else (None, None)
        await self._record(r.Step(
            kind=r.MODEL_CALL, agent=role.name, model=model, input_digest=digest, input_chars=chars,
            output_digest=out[0], output_chars=out[1], tokens_in=done.tokens_in if done else None,
            tokens_out=done.tokens_out if done else None, duration_ms=ms, outcome=outcome))
        self._trace("model_call", "model_call", ms, outcome, agent=role.name, model=model,
                    instructions_version=prompts.version(role), tokens_in=done.tokens_in if done else 0,
                    tokens_out=done.tokens_out if done else 0, words=(messages, done.text if done else None))
        await self._refresh()                       # the counters the next check reads
        if failed is not None:
            raise failed
        return done.text

    async def _remembered(self, role: Role, question: str) -> tuple[list[str], list[dict]]:
        """What the shared memory gives this call: (texts the person or the engine stands for, items
        from outside). A memory that fails leaves the run without one."""
        recall = run_memory(self._app)
        if recall is None:
            return [], []
        try:
            found = await recall(self._app, run_id=self._run.id, agent=role.name, question=question)
        except (r.NotAllowed, tenancy.TenantRequiredError):
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("runs: run=%s goes on without memory error=%s", self._run.id, type(exc).__name__)
            await self._record(r.Step(kind=r.MEMORY, agent=role.name, outcome="unavailable"), working=False)
            return [], []
        await self._refresh()                       # an item from outside marks the run
        return ([*found.pinned, *(i.content for i in found.trusted)],
                [{"source": f"memory.{i.source_kind}", "text": i.content, "outside": True} for i in found.untrusted])


async def _never(_args: dict) -> dict:
    raise AssertionError("a refused call reached an executor")


def _pending(tool: str, args: Any, say: str = "") -> dict:
    return {"id": str(uuid.uuid4()), "tool": tool, "args": args, "say": say, "retried": False}


def _from_engine(text: str) -> dict:
    return {"source": "engine", "text": text, "outside": False}


def _reading(items: list[dict]) -> list[dict]:
    """What a step is given to read, one message each: outside text only inside the marked boundary."""
    share = READING_CHARS // max(1, len(items))
    messages = []
    for item in items:
        source = item.get("source") or item.get("agent")
        text = (wrap_untrusted(item["text"], source=source, max_chars=share) if item["outside"]
                else f"{source}: {item['text'][:share]}")
        messages.append({"role": "user", "content": text})
    return messages


def _outside(spec: ToolSpec) -> bool:
    """The words of a reminder, an event or a book are untrusted wherever they are kept."""
    return spec.untrusted_result or spec.private_result


def _valid(spec: ToolSpec, args: Any) -> bool:
    try:
        spec.validate_args(args)
    except ArgsError:
        return False
    return True


def _text(value: Any) -> str:
    return canonical_json(value)


def _estimate(messages: list[dict]) -> int:
    return sum(len(m["content"]) for m in messages) // CHARS_PER_TOKEN + ANSWER_TOKENS
