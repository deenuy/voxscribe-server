""""Remember that ..." and "forget that ..." typed in Ask, done by rule as the same words are in a conversation
(app/local/memory_store/voice.py). In a session of a project they are kept in that project's memory. Outside, they are the
spoken tools themselves, with their lines, their switch and their audit rows. Only what the person typed is looked at. The
same words in a file or in an answer are text like any other, and change nothing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.local.ask.project import Project
from app.local.memory_store import records as r
from app.local.memory_store import service, voice
from app.local.memory_store.projects import ProjectMemory
from app.local.tools import builtin
from app.local.tools import runtime as tool_runtime
from app.local.tools.network import product_mode
from app.local.tools.runtime import CallContext

KEPT = "Saved to this project's memory."
WAITS = "Saved to this project's memory, but not used until you confirm it under Memory."
CONFLICT = "Saved to this project's memory, but it does not match something that is already there. You can settle it under Memory."
GONE = "Removed from this project's memory."
GONE_EVERYWHERE = "Removed from this project's memory, and from your chat history."
NOT_ONE = "I did not find one item in this project's memory with those words. You can remove it under Memory."
NOT_KEPT = "I could not save that."

_KIND = ((r.DECISION, re.compile(r"\b(?:we|i)(?:'ve| have)? (?:decided|agreed|chose|chosen|settled|picked|will go with)\b", re.IGNORECASE)),
         (r.PREFERENCE, re.compile(r"\b(?:(?:i|we) (?:prefer|like|want)|always|never)\b", re.IGNORECASE)))


def kind_of(said: str) -> str:
    return next((kind for kind, words in _KIND if words.search(said)), r.FACT)


@dataclass(frozen=True)
class Done:
    line: str
    item: str | None = None             # what was kept, for the receipt under the answer


async def first(app, project: Project | None, thread: str, text: str) -> tuple[str, list[Done]]:
    """(what is left to answer, what happened). The sentences at the front that ask to remember or to forget are done, and the
    rest is the question. Without a project they are done where the person has a memory of their own: the personal product."""
    said, rest = [], text.strip()
    if project is None and product_mode(app) != "personal":
        return rest, said
    while rest:
        head, _, tail = _sentence(rest)
        if (args := voice.match_remember(head)) is not None:
            said.append(await _remember(app, project, thread, args["what"]) if project else await _outside(app, thread, builtin.MEMORY_REMEMBER, args))
        elif (args := voice.match_forget(head)) is not None:
            said.append(await _forget(app, project, args) if project and args["what"] != voice.THE_LAST else await _outside(app, thread, builtin.MEMORY_FORGET, args))
        else:
            break
        rest = tail.strip()
    return rest, said


async def _outside(app, thread: str, tool: str, args: dict) -> Done:
    async def do(valid: dict):
        return await (voice.remember(app, valid, ref=thread) if tool == builtin.MEMORY_REMEMBER else voice.forget(app, valid))
    outcome = await tool_runtime.call(app, tool, args, CallContext(session_id=None, turn_id=None), do)
    return Done(outcome.line, outcome.receipt.result_ref if outcome.receipt is not None and tool == builtin.MEMORY_REMEMBER else None)


async def _forget(app, project: Project, args: dict) -> Done:
    history = bool(args.get("history"))
    if not await ProjectMemory.for_app(app).delete_matching(args["what"], project.id, history=history):
        return Done(NOT_ONE)
    return Done(GONE_EVERYWHERE if history else GONE)


def _sentence(text: str) -> tuple[str, str, str]:
    m = re.search(r"(?<=[.!?])\s+(?=[A-Z])|\n+", text)
    return (text[:m.start()], m.group(), text[m.end():]) if m else (text, "", "")


async def _remember(app, project: Project, thread: str, what: str) -> Done:
    subject, predicate = voice.fact_of(what)
    try:
        item = await service.remember(app, r.NewItem(
            scope=r.PROJECT, project_id=project.id, type=r.SEMANTIC, kind=kind_of(what), content=what[0].upper() + what[1:], source_kind=r.SOURCE_TURN,
            source_ref=thread, subject=subject, predicate=predicate))
    except r.MemoryRefused:
        return Done(NOT_KEPT)
    return Done({r.QUARANTINED: WAITS, r.CONFLICT: CONFLICT}.get(item.state, KEPT), item.id)
