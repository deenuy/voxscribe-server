"""A voice turn for a client elsewhere (VOX-RPL-013, VOX-WAK-013, VOX-SAF; IDS-DSK-011).

    POST /v1/voice/turns                   {text, sessionId?, turnId?, screen?, answers?, about?, heard?, draft?, keep?}
    POST /v1/voice/turns/{turnId}/stop
    POST /v1/voice/turns/{turnId}/heard    {clauses, cut?, pauseMs?, writtenMs?, soundMs?, networkMs?, voiceMs?, stopMs?, sound?, hint?}
    POST /v1/voice/drafts                  {text, sessionId?, utteranceId?, revision?}
    DELETE /v1/voice/drafts/{utteranceId}?revision=

A voice client on another machine sends the words it heard and speaks back only the sentences this
route returns, in order. The turn is a turn of a voice session (app/local/turns/client_sessions.py):
the same rules, conversation, gate and records as on the engine's own microphone. Nothing is played
here: the answer is text.

`sessionId` carries a conversation from turn to turn. Without one, or with one that has ended, the
turn opens a new session; the id to send next is in the answer. `turnId`, a UUID the client chose,
makes sending a turn again safe: a turn that ran to its end is answered as it was, not run twice.

With `screen: true` the answer also comes with `cards` (app/local/cards.py): an agenda, a checklist, or a preview of something that
is done only after a yes. A person who answers a preview on the screen sends their yes with `answers`, the `turnId` of
the preview, within its `expiresAt`. A yes to any other preview does nothing.

`about` is a tool's id (GET /v1/tools) when the words were typed on that tool's own page: "Who wrote AI-Powered Search?" is
then about a book, and not about a play. It only narrows. That tool answers, with the rules and permissions of any turn, or
the answer says kindly that it cannot; nothing else is asked, and nothing goes to the web in its place.

A sentence with `progress: true` says that the work has begun ("I'm looking that up"). It is said like any other and is no
part of the answer: with a `runId`, the answer is GET /v1/runs/{id}/result.

With `Accept: text/event-stream` each sentence is sent as soon as the gate has decided it, then one
`done`. The ids are also in the headers X-Voice-Session and X-Voice-Turn, which arrive before the
first sentence, so that a client that stops a reply can go on in the same session. A client that
disconnects stops the reply. Without it the answer is one JSON object when the turn is over.

    event: sentence   {"index": 0, "text": "...", "decision": "pass", "category": "ok", "progress": false}
    event: done       {"turnId", "sessionId", "route", "policyVersion", "endSession", "runId"?, "cards"?}

`decision` is `pass`, or `replace` when a scripted line of the engine's stands in the sentence's
place. `route` says what answered: reminder, clock, calculator (and the other tools of
turns/local_tools.py), cancel, delegate, delivery, llm, closing, repeat, length, stop,
readback_lost, gate_fault, or `control.<name>` (slower, faster, volume_up,
volume_down, hold), which has no sentence and is for the client's own voice to act on.

With `keep` a client that is gone has lost its connection, and the turn goes on (app/local/turns/kept.py). The same `turnId` again
then gives the same turn: read along from its first sentence while it runs, told as it was when it is over, or from what was
kept after the engine was started again. Such a client says with `stop` that the person spoke over the reply. `keepsTurns` of
GET /v1/wake/profile says that the engine knows this.

`heard`: when a reply is over, or the person spoke over it, the client says how many of its clauses were played to their end
and how long the person waited. The conversation then holds what they heard and not what was sent. It is a count and
durations, never words. It goes in a request of its own, and with the next turn (`heard`, with its `turnId`) while that one
has no answer yet: it is counted once.

`drafts`: while the client still waits to see whether the person is finished, it may send the words so far. The reply model
starts on them and nothing else does: no rule, no tool, no record. The turn that follows is what counts; it takes the draft
when it holds the same words. The client numbers the drafts of one utterance, says with the turn (`draft`) which one was
the last, and withdraws them when the person goes on speaking, so that an old one is never taken for a new one. Personal
product only.

Nothing the person said or the model wrote is logged here: the log records counts and outcomes only.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.local.cards import AnyCard, Progress
from app.local.errors import InvalidRequestError
from app.local.turns import heard as hearing
from app.local.turns import kept, one, taken_back
from app.local.turns.client_sessions import Done, RunningTurn, client_sessions
from app.local.turns.text_reply import Late, Sentence

router = APIRouter(prefix="/v1/voice", tags=["voice"])
log = logging.getLogger("app.local.routers.voice_turns")

# What the person said is bounded like a chat message; the same bound applies to the words heard.
MAX_TEXT_CHARS = 2000

EVENT_STREAM = "text/event-stream"


MAX_WAIT_MS = 600_000
Ms = Annotated[int, Field(ge=0, le=MAX_WAIT_MS)]


class HintCounts(BaseModel):
    """What the audio model on the client said of the pauses of this turn, against what the person did (voice/turn_hint.py)."""

    pauses: int = Field(0, ge=0, le=1000)
    wentOn: int = Field(0, ge=0, le=1000)
    early: int = Field(0, ge=0, le=1000)
    wrong: int = Field(0, ge=0, le=1000)
    held: int = Field(0, ge=0, le=1000)
    savedMs: Ms = 0


class HeardReply(BaseModel):
    clauses: int = Field(ge=0, le=1000)     # of the reply, played to their end
    cut: bool = False                       # the person spoke over it or ended the conversation
    pauseMs: Ms | None = None               # silence after their last word, until the turn was taken to be over
    writtenMs: Ms | None = None             # from then until the words were written down
    soundMs: Ms | None = None               # from then until the first sound of the reply

    networkMs: Ms | None = None             # the words to the engine and its first sentence back, without the engine's own time
    voiceMs: Ms | None = None               # from the first sentence there until its first sound
    stopMs: Ms | None = None                # from the first sound of an interruption until the reply was told to stop
    sound: Literal["microphone", "replay", "synthetic"] | None = None        # where the sound came from
    hint: HintCounts | None = None
    unfounded: bool = False                 # said later of a cut: nobody had spoken, it was a noise or the reply itself

    def report(self) -> hearing.Report:
        h = self.hint
        return hearing.Report(
            self.clauses, self.cut, self.pauseMs, self.writtenMs, self.soundMs, self.networkMs, self.voiceMs, self.stopMs, self.sound,
            None if h is None else {"pauses": h.pauses, "went_on": h.wentOn, "sooner": h.early, "wrong": h.wrong, "held": h.held,
                                    "saved_ms": h.savedMs}, self.unfounded)


class HeardBefore(HeardReply):
    turnId: UUID


class HeardCounted(BaseModel):
    counted: bool       # false: it was counted before, or the turn is not known any more


Revision = Annotated[int, Field(ge=0, le=10_000)]


class DraftRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    sessionId: Annotated[str, Field(max_length=64)] | None = None
    utteranceId: UUID | None = None     # the client's own, one for each time the person speaks
    revision: Revision = 0              # higher each time the words of an utterance are sent


class DraftSent(BaseModel):
    utteranceId: UUID
    revision: Revision


class TurnStopped(BaseModel):
    stopped: bool


class TakenBack(BaseModel):
    takenBack: bool     # false: it did something, or may have. Its answer stands and has to be said


class DraftWithdrawn(BaseModel):
    stopped: bool       # false: nothing of it was running


class DraftStarted(BaseModel):
    started: bool       # false: a rule will answer this, or this conversation needs more than a draft knows


class VoiceTurnRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_CHARS)
    sessionId: Annotated[str, Field(max_length=64)] | None = None
    turnId: UUID | None = None
    screen: bool = False
    show: bool = False              # the answer is heard and also seen: `look` comes before its first sentence
    answers: UUID | None = None
    about: Annotated[str, Field(max_length=80)] | None = None       # the id of the tool that these words are about
    heard: HeardBefore | None = None        # what was heard of an earlier reply, when that is not acknowledged yet
    draft: DraftSent | None = None          # the last draft of these words; any other is an old one
    keep: bool = False              # with `turnId`: the client leaving is a lost connection. The turn goes on, and sent again it is told and not run again


class SpokenSentence(BaseModel):
    text: str
    decision: str     # "pass": speak the sentence as it is; "replace": speak this text instead
    category: str
    progress: bool = False      # it says that the work has begun, and is no part of the answer

    @classmethod
    def of(cls, sentence: Sentence) -> SpokenSentence:
        return cls(text=sentence.text, decision=sentence.decision, category=sentence.category, progress=isinstance(sentence.text, Progress))


class VoiceTurnDone(BaseModel):
    """The `done` event."""

    turnId: str
    sessionId: str      # send it with the next turn
    route: str
    policyVersion: str
    endSession: bool    # the conversation is over: the next turn needs the wake phrase
    runId: str | None = None
    told: list[str] | None = None   # notifications whose lines are in this reply. Report each to /v1/notifications/{id}/receipts
    cards: list[AnyCard] | None = None      # the answer for a screen

    @classmethod
    def fields_of(cls, done: Done) -> dict:
        return dict(turnId=done.turn_id, sessionId=done.session_id, route=done.route,
                    policyVersion=done.policy_version, endSession=done.end_session,
                    runId=done.run_id, told=list(done.told) or None, cards=list(done.cards) or None)


class VoiceTurnResponse(VoiceTurnDone):
    sentences: list[SpokenSentence]


async def _client_gone(request: Request) -> None:
    """Returns when the client has disconnected. (Request.is_disconnected() never says so behind an
    http middleware: it only looks at a message that is there already.)"""
    while (await request.receive())["type"] != "http.disconnect":
        pass


def _frame(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _frames(turn: RunningTurn, request: Request) -> AsyncIterator[str]:
    index, shown, run = turn.first_index, not turn.show, None
    async for sentence in turn.follow(lambda: _client_gone(request)):
        if run is None and (run := taken_back.work_begun(request.app, turn)) is not None:
            yield _frame("run", {"runId": run})
        if not shown and not isinstance(sentence.text, Late):      # a line said because the answer is late has nothing to show
            shown = True
            yield _frame("look", {"route": turn.source, "ms": turn.first_ms, "cards": [c.model_dump(mode="json") for c in turn.to_see()]})
        yield _frame("sentence", {"index": index, **SpokenSentence.of(sentence).model_dump()})
        index += 1
    if turn.done is not None:
        yield _frame("done", VoiceTurnDone(**VoiceTurnDone.fields_of(turn.done))
                     .model_dump(mode="json", exclude_none=True))


@router.post("/turns", response_model=VoiceTurnResponse, response_model_exclude_none=True,
             responses={200: {"content": {EVENT_STREAM: {"schema": {"type": "string"}}}}})
async def voice_turn(request: Request, body: VoiceTurnRequest):
    """The reply to one heard turn, as gate-approved sentences ready to speak in order. With `show`, the event stream begins
    with `look`: who answers, how many milliseconds the first sentence took, and the answer's cards, if it has any."""
    heard = one.name_in(request.app, body.text.strip(), typed=body.screen)
    if not heard:
        raise InvalidRequestError("the words heard are empty")

    how = dict(
        about=body.about, screen=body.screen, show=body.show, answers=str(body.answers) if body.answers else None, session_id=body.sessionId, turn_id=str(body.turnId) if body.turnId else None,
        heard=(str(body.heard.turnId), body.heard.report()) if body.heard else None,
        drafted=(str(body.draft.utteranceId), body.draft.revision) if body.draft else None,
        tenant=getattr(request.state, "tenant", None),
        identity=getattr(request.state, "identity", None))
    sessions = client_sessions(request.app)
    turn = await (kept.start(sessions, heard, **how) if body.keep and body.turnId else sessions.start(heard, **how))

    if EVENT_STREAM in request.headers.get("accept", ""):
        return StreamingResponse(_frames(turn, request), media_type=EVENT_STREAM, headers={
            "Cache-Control": "no-store", "X-Voice-Session": turn.session_id,
            "X-Voice-Turn": turn.turn_id})

    sentences = [s async for s in turn.follow(lambda: _client_gone(request))]
    done = turn.done or Done(turn.turn_id, turn.session_id, turn.route, "", False)
    return VoiceTurnResponse(sentences=[SpokenSentence.of(s) for s in sentences[turn.stands_from:]],
                             **VoiceTurnDone.fields_of(done))


@router.post("/turns/{turn_id}/heard", response_model=HeardCounted)
async def voice_heard(request: Request, turn_id: UUID, body: HeardReply):
    """What the person heard of the reply to a turn, and how long they waited for it."""
    counted = await client_sessions(request.app).heard(str(turn_id), body.report(), tenant=getattr(request.state, "tenant", None))
    return HeardCounted(counted=counted)


@router.post("/turns/{turn_id}/take-back", response_model=TakenBack)
async def voice_take_back(request: Request, turn_id: UUID):
    """The person went on before the answer to this turn had a sound. True when the turn only answered and did nothing: it is gone, and the
    client asks the whole question. False when it stands: a timer was started, a yes was taken, work was begun, or it is not known."""
    return TakenBack(takenBack=await taken_back.take_back(request.app, str(turn_id), getattr(request.state, "tenant", None)))


@router.post("/turns/{turn_id}/stop", response_model=TurnStopped)
async def voice_stop(request: Request, turn_id: UUID):
    """The person spoke over the reply to a turn with `keep`, or ended the conversation: nothing more of it is made."""
    return TurnStopped(stopped=kept.stop(client_sessions(request.app), str(turn_id), getattr(request.state, "tenant", None)))


@router.post("/drafts", response_model=DraftStarted)
async def voice_draft(request: Request, body: DraftRequest):
    """Start the reply model on words that may still change. Nothing is answered or kept here."""
    started = await client_sessions(request.app).draft(
        one.name_in(request.app, body.text.strip()), session_id=body.sessionId, tenant=getattr(request.state, "tenant", None), revision=body.revision,
        utterance=str(body.utteranceId) if body.utteranceId else None,
        identity=getattr(request.state, "identity", None)) if body.text.strip() else False
    return DraftStarted(started=started)


@router.delete("/drafts/{utterance_id}", response_model=DraftWithdrawn)
async def voice_draft_withdrawn(request: Request, utterance_id: UUID, revision: Revision):
    """The person went on speaking: what was started on these words, up to this revision, is stopped and not started again."""
    return DraftWithdrawn(stopped=client_sessions(request.app).withdraw(str(utterance_id), revision, tenant=getattr(request.state, "tenant", None)))
