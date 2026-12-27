"""A spoken turn's reply, decided by the engine (VOX-RPL, VOX-SAF; IDS-DSK-011).

A voice client on another machine sends the words it heard and speaks back only the sentences this
route returns. Every sentence goes through the same gate the voice host uses on the engine's own
machine, before it may be spoken: the policy engine's verdict, then the host floor. A sentence the
gate refuses is replaced by the policy's fixed phrase for that outcome. A gate that fails or is
unavailable replaces the whole reply with the policy's fail-closed line. The model's text is never
returned in place of a refused sentence.

Nothing the person said or the model wrote is logged here: the log records counts and outcomes only.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from voxscribe.session.ports import GATE_PASS

from app.local.errors import InvalidRequestError
from app.local.gate import refusal_phrase
from app.local.reply_chain import talker_sentences
from app.local.voice.adapters.gate_policy import (
    CorePolicyGate,
    TurnGate,
    resolve_mode,
    session_policy,
)

router = APIRouter(prefix="/v1/voice", tags=["voice"])
log = logging.getLogger("app.local.routers.voice_turns")

# A reply is a few sentences. More than this is cut and not spoken: a bounded reply bounds the gate's work.
MAX_SENTENCES = 12
# What the person said is bounded like a chat message; the same bound applies to the words heard.
MAX_TEXT_CHARS = 2000

DECISION_PASS = "pass"
DECISION_REPLACE = "replace"


class VoiceTurnRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)


class SpokenSentence(BaseModel):
    text: str
    decision: str     # "pass": speak the sentence as it is; "replace": speak this text instead
    category: str


class VoiceTurnResponse(BaseModel):
    sentences: list[SpokenSentence]
    policyVersion: str


def _replace(text: str, category: str) -> SpokenSentence:
    return SpokenSentence(text=text, decision=DECISION_REPLACE, category=category)


@router.post("/turns", response_model=VoiceTurnResponse)
async def voice_turn(request: Request, body: VoiceTurnRequest) -> VoiceTurnResponse:
    """The reply to one heard turn, as gate-approved sentences ready to speak in order."""
    heard = body.text.strip()
    if not heard:
        raise InvalidRequestError("the words heard are empty")

    app = request.app
    policy = session_policy(app)
    mode = resolve_mode(getattr(app.state, "profile", None), getattr(app.state, "settings", None))
    inner = CorePolicyGate(policy)
    gate = TurnGate(inner)
    fail_closed = inner.fail_closed_phrase

    spoken: list[SpokenSentence] = []
    try:
        source = talker_sentences(app, None, heard)
        async for sentence in source.sentences:
            if len(spoken) >= MAX_SENTENCES:
                break
            verdict = gate.check(sentence, (), user_text=heard)
            if verdict.decision == GATE_PASS:
                spoken.append(SpokenSentence(text=sentence, decision=DECISION_PASS, category="ok"))
            else:
                spoken.append(_replace(refusal_phrase(verdict.category, mode), verdict.category))
    except Exception as exc:  # noqa: BLE001 - fail closed: the model's text is not returned
        log.error("voice turn: reply failed, fail-closed line used error=%s", type(exc).__name__)
        text, _decision, category = gate.fallback(fail_closed)
        return VoiceTurnResponse(sentences=[_replace(text, category or "gate_error")],
                                 policyVersion=inner.policy_version)

    if not spoken:
        text, _decision, category = gate.fallback(fail_closed)
        spoken = [_replace(text, category)] if text else []

    log.info("voice turn: %d sentence(s), %d replaced", len(spoken),
             sum(1 for s in spoken if s.decision == DECISION_REPLACE))
    return VoiceTurnResponse(sentences=spoken, policyVersion=inner.policy_version)
