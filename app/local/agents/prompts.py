"""What a role's model is told beside its own instructions, and the form its reply must have. Pure.

A step in which a model may ask for something is answered with one JSON object, and the model server is
given the shapes that object may have, so a small model cannot answer in a tool-calling dialect of its
own (one such reply came back empty). It is a form, not a permission: no tool is bound to the model, and
the engine checks what comes back as if nothing had been said about its shape.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import datetime, tzinfo

from app.local.agents.changes import CHANGES, asked_args
from app.local.agents.roles import Role
from app.local.tools.spec import ToolSpec
from app.local.turns.untrusted import RULE

ANSWER = "one to three short, plain sentences, with no list and no link"
ANSWER_ONLY = f"Reply with the answer alone: {ANSWER}."
CHOOSE = f'Reply with one JSON object and nothing else. When you can answer: {{"answer": "<{ANSWER}>"}}.'
TO_HAND_OVER = 'To give a step to a role: {"hand_to": "<role>", "task": "<what to do>"}. The roles are:'
TO_USE_A_TOOL = 'To use a tool: {"tool": "<name>", "args": {...}}. One tool at a time, and only these:'
FROM_PASSAGES = ("Answer the question from the numbered passages alone: one or two short, plain sentences, with no list and no link. "
                 "End each sentence with the number of the passage it rests on, as [1]. Name no book, no author and no page yourself: they "
                 "are added from the number. When the passages do not answer the question, reply with NO ANSWER and nothing else.")
FROM_SUMMARY = ("Answer the question from this summary alone: one or two short, plain sentences, with no list and no link. When it does not "
                "answer the question, reply with NO ANSWER and nothing else.")
VERDICT = 'Reply with one JSON object and nothing else: {"verdict": "pass" or "block", "reason": "<one short sentence>"}.'

_TEXT = {"type": "string"}


def _object(**properties) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties)}


VERDICT_FORM = _object(verdict={"type": "string", "enum": ["pass", "block"]}, reason=_TEXT)


def system(role: Role, *parts: str) -> str:
    return "\n".join([role.instructions, RULE, *parts])


def in_words(spec: ToolSpec) -> str:
    """One tool as a model sees it: the operator's summary and the argument schema, on one line."""
    return f"{spec.name}: {spec.summary} args schema: {json.dumps(asked_args(spec), separators=(',', ':'))}"


def handing_over(roles: Iterable[Role]) -> tuple[str, dict]:
    """(the words, the form) of a step that may answer or hand work to one of these roles."""
    roles = list(roles)
    words = "\n".join([CHOOSE, TO_HAND_OVER, *(f"{role.name}: {role.purpose}" for role in roles)])
    return words, {"anyOf": [_object(answer=_TEXT), _object(
        hand_to={"type": "string", "enum": [role.name for role in roles]}, task=_TEXT)]}


def using_tools(specs: Iterable[ToolSpec]) -> tuple[str, dict]:
    """The same for a step that may answer or use one of these tools."""
    specs = list(specs)
    return "\n".join([CHOOSE, TO_USE_A_TOOL, *map(in_words, specs)]), {"anyOf": [_object(answer=_TEXT), *(
        _object(tool={"type": "string", "enum": [spec.name]}, args=_shape(asked_args(spec))) for spec in specs)]}


def _shape(schema: dict) -> dict:
    """A schema without the parts a grammar cannot hold. The engine checks the whole one."""
    if schema["type"] == "object":
        return {**schema, "properties": {k: _shape(v) for k, v in schema["properties"].items()}}
    return {k: v for k, v in schema.items() if k in ("type", "enum")}


def clock(now: datetime, tz: tzinfo, zone_name: str) -> str:
    """The present moment, for a step that may use a tool: "tomorrow at nine" needs it."""
    here = now.astimezone(tz)
    return f"It is {here:%A} {here.day} {here:%B %Y, %H:%M} on the person's clock ({zone_name})."


def version(role: Role) -> str:
    """The version of everything fixed that this role's model is told. It changes with the role's own
    instructions, with any sentence above and with what is left out of a tool's arguments, so a recorded evaluation never outlives them."""
    own = [FROM_PASSAGES, FROM_SUMMARY] if role.name == "bookhound" else []
    written = repr(sorted((name, change.written, dict(change.asks)) for name, change in CHANGES.items()))
    fixed = "\n".join([role.instructions, RULE, ANSWER_ONLY, CHOOSE, TO_HAND_OVER, TO_USE_A_TOOL, VERDICT, written, *own])
    return f"{role.instructions_version}-{hashlib.sha256(fixed.encode()).hexdigest()[:8]}"
