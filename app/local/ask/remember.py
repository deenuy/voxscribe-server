""""Remember that ..." and "forget that ..." in a session of a project: kept in that project's memory, by rule, as the same
words are in a conversation (app/local/memory_store/voice.py). Only what the person typed is looked at. The same words in a
file or in an answer are text like any other, and change nothing.
"""
from __future__ import annotations

import re

from app.local.ask.project import Project
from app.local.memory_store import records as r
from app.local.memory_store import service, voice
from app.local.memory_store.projects import ProjectMemory

KEPT = "Saved to this project's memory."
WAITS = "Saved to this project's memory, but not used until you confirm it under Memory."
CONFLICT = "Saved to this project's memory, but it does not match something that is already there. You can settle it under Memory."
GONE = "Removed from this project's memory."
NOT_ONE = "I did not find one item in this project's memory with those words. You can remove it under Memory."
NOT_KEPT = "I could not save that."

_KIND = ((r.DECISION, re.compile(r"\b(?:we|i)(?:'ve| have)? (?:decided|agreed|chose|chosen|settled|picked|will go with)\b", re.IGNORECASE)),
         (r.PREFERENCE, re.compile(r"\b(?:(?:i|we) (?:prefer|like|want)|always|never)\b", re.IGNORECASE)))


def kind_of(said: str) -> str:
    return next((kind for kind, words in _KIND if words.search(said)), r.FACT)


async def first(app, project: Project, thread: str, text: str) -> tuple[str, list[str]]:
    """(what is left to answer, what happened). The sentences at the front that ask to remember or to forget are done, and the
    rest is the question."""
    said, rest = [], text.strip()
    while rest:
        head, _, tail = _sentence(rest)
        if (args := voice.match_remember(head)) is not None:
            said.append(await _remember(app, project, thread, args["what"]))
        elif (args := voice.match_forget(head)) is not None:
            gone = await ProjectMemory.for_app(app).delete_matching(args["what"], project.id)
            said.append(GONE if gone else NOT_ONE)
        else:
            break
        rest = tail.strip()
    return rest, said


def _sentence(text: str) -> tuple[str, str, str]:
    m = re.search(r"(?<=[.!?])\s+(?=[A-Z])|\n+", text)
    return (text[:m.start()], m.group(), text[m.end():]) if m else (text, "", "")


async def _remember(app, project: Project, thread: str, what: str) -> str:
    subject, predicate = voice.fact_of(what)
    try:
        item = await service.remember(app, r.NewItem(
            scope=r.PROJECT, project_id=project.id, type=r.SEMANTIC, kind=kind_of(what), content=what[0].upper() + what[1:], source_kind=r.SOURCE_TURN,
            source_ref=thread, subject=subject, predicate=predicate))
    except r.MemoryRefused:
        return NOT_KEPT
    return {r.QUARANTINED: WAITS, r.CONFLICT: CONFLICT}.get(item.state, KEPT)
