"""Reply chain: the reply model, the thinker's search and the reply bookkeeping for wake sessions.

The voice host's reply stage (voxscribe.session.stages.reply) does the speaking: it gates every
sentence before synthesis and plays what passed. This module supplies the two ends of it,
through the Delegate and SessionStore adapters in app/local/voice/adapters:

  begin_reply()       write the turns row and pre-write the replies row. The store then writes
                      the gate's heard record (gate_records.record_heard), so a gate record
                      exists before anything is played (G1)
  talker_sentences()  the talker: the reply model's sentences for one turn, split at
                      punctuation. It has no tools
  search_answer()     the thinker: `web.search` through the tool runtime on the delegate lane
                      (app/local/voice/delegate_lane.py); its audit row carries the task id
  finish_reply()      update the replies row, write the behaviour log (G6), played_at and
                      the latency ledger, then publish the reply event over meeting_bus. The
                      gate's records for the reply are not written here: they have their own
                      transaction (gate_records.flush_reply), so a failed reply row update
                      does not take them with it

Latency budget (idle MacBook): turn_end to first_audio under 1.5 s.
TTS: Kokoro-ONNX primary, macOS say fallback (see tts_engine.py).
LLM: Ollama streaming (see llm_adapter.py).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.local import assembled
from app.local.memory_store import uses
from app.local.observability import trace as traces
from app.local.usage.features import doing

log = logging.getLogger("app.local.reply_chain")

_OLLAMA_TIMEOUT_S  = 30.0   # llama3.2 first-token <3s warm, ~8s cold; 30s covers first-time load
_FALLBACK_PHRASE   = "I'm sorry, I didn't catch that. Could you say it again?"
_THINKING_PHRASE   = "hm"
THINKING_PHRASE    = _THINKING_PHRASE   # spoken as the reply's cue
FALLBACK_PHRASE    = _FALLBACK_PHRASE   # recorded when the reply model yields nothing
_SENTENCE_RE       = re.compile(r'[.!?]["\')\]]*\s+')


def _sentence_stream(
    user_text: str,
    model: str,
    timeout_s: float,
    history: list[dict] | None = None,
    system_prompt: str | None = None,
    recency_note: str | None = None,
    spare_model: str | None = None,
    opening: asyncio.Future[str] | None = None,
) -> AsyncIterator[str]:
    """Stream LLM tokens and yield complete sentences at punctuation boundaries. Raises
    spare.ModelDown when neither `model` nor `spare_model` answers (voice/spare.py)."""
    from app.local.llm_adapter import stream_reply
    from app.local.voice import spare

    def ask(name: str) -> AsyncIterator[str]:
        return stream_reply(user_text, model=name, history=history, system_prompt=system_prompt, recency_note=recency_note)

    return _sentence_stream_from_tokens(spare.words(ask, model, spare_model), timeout_s, opening)


async def _sentence_stream_from_tokens(
    token_source: AsyncIterator[str],
    timeout_s: float,
    opening: asyncio.Future[str] | None = None,
) -> AsyncIterator[str]:
    """Yield sentences from a stream of the model's words. `opening` is given the first clause while its sentence is
    still being written, when it may be said by itself (voice/opening.py)."""
    from app.local.voice.opening import first_clause

    buf, began = "", False
    try:
        async with asyncio.timeout(timeout_s):
            async for token in token_source:
                buf += token
                if opening is not None and not began and not opening.done() and (clause := first_clause(buf)) is not None:
                    opening.set_result(clause)
                while True:
                    m = _SENTENCE_RE.search(buf)
                    if not m:
                        break
                    sentence = buf[: m.end()].strip()
                    buf, began = buf[m.end():], True        # only the first sentence has an opening
                    if sentence:
                        yield sentence
    except TimeoutError:
        log.warning("reply_chain: the reply model's words timed out")
    if buf.strip():
        yield buf.strip()


async def warm_phrase_cache(extra: tuple[str, ...] = ()) -> None:
    """Pre-render all fixed gate phrases at startup for zero-latency refusals (V1-P03).
    `extra`: the loaded policy pack's scripted fallback line."""
    from app.local.gate import (
        ACTION_CLAIM_PHRASE,
        CLASSROOM_REFUSAL_PHRASE,
        DEFAULT_REFUSAL_PHRASE,
        SENIORCARE_ESCALATION_PHRASE,
    )
    from app.local.tts_engine import prerender_phrase
    for phrase in (_THINKING_PHRASE, DEFAULT_REFUSAL_PHRASE,
                   CLASSROOM_REFUSAL_PHRASE, SENIORCARE_ESCALATION_PHRASE,
                   ACTION_CLAIM_PHRASE, *extra):
        if phrase:
            await prerender_phrase(phrase)


def _now_z() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class ReplyRecord:
    """The rows one turn's reply writes, created by begin_reply()."""

    meeting_id: str
    turn_n: int
    user_text: str
    mode: str
    model: str
    turn_id: str
    reply_id: str
    ledger_id: str
    reply_pre_written: bool = False
    # Gate records (app/local/gate_records.py). `policy` is the PolicyStamp the session runs
    # under; `gate_events` is the reply's journal of gate evaluations, filled by TurnGate.
    policy: object | None = None
    gate_events: list = field(default_factory=list)
    gate_events_written: int = 0
    heard_written: bool = False       # the heard row is in the ledger
    outcome_written: bool = False     # the journal and the outcome row are in the ledger


def reply_settings(settings) -> tuple[str, str]:
    """(reply model, gate mode) from settings."""
    model = getattr(settings, "voice_reply_model", "llama3.2")
    mode = getattr(settings, "voice_mode", "default") if settings is not None else "default"
    return model, mode


async def begin_reply(pool, meeting_id: str, turn_n: int, user_text: str, *,
                      model: str, mode: str, turn_id: str | None = None) -> ReplyRecord:
    """Write the turns row and pre-write the replies row before anything is played. `turn_id` is
    the identifier the caller already gave the turn; a new one without it."""
    rec = ReplyRecord(meeting_id=meeting_id, turn_n=turn_n, user_text=user_text or "",
                      mode=mode, model=model, turn_id=turn_id or str(uuid.uuid4()),
                      reply_id=str(uuid.uuid4()), ledger_id=str(uuid.uuid4()))
    started_z = _now_z()
    try:
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO turns (id, meeting_id, turn_n, user_text, started_at)"
                " VALUES (%s, %s, %s, %s, %s)",
                (rec.turn_id, meeting_id, turn_n, rec.user_text, started_z),
            )
            await conn.commit()
    except Exception:
        log.exception("reply_chain: failed to write turn row meeting_id=%s", meeting_id)

    # Placeholder text now; finish_reply() updates the row with the real content. The gate's
    # records are not written here: they are append-only and never hold a placeholder.
    try:
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO replies (id, meeting_id, turn_n, text, model, gate_category, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (rec.reply_id, meeting_id, turn_n, "", model, "pending", started_z),
            )
            await conn.commit()
        rec.reply_pre_written = True
    except Exception:
        log.exception("reply_chain: failed to pre-write reply row meeting_id=%s", meeting_id)
    return rec


@dataclass
class ReplySource:
    """What talker_sentences() returns; the Delegate adapter turns it into a ReplyStream."""

    sentences: AsyncIterator[str]
    source: str


def route_turn(settings, user_text: str) -> tuple[str, str] | None:
    """The pre-router's verdict: ("clock", answer), ("search", query) or None."""
    from app.local import pre_router

    return pre_router.route(user_text or "", settings) if settings else None


_ENGINE_IDENTITY = "You are a helpful voice assistant."


def _identity(persona) -> str:
    """The prompt's first sentence. `persona` is the session's SessionSettings (or anything
    with assistant_name and persona_label); both are validated labels, never free text."""
    name = getattr(persona, "assistant_name", "") or ""
    if not name:
        return _ENGINE_IDENTITY
    label = getattr(persona, "persona_label", "") or "assistant"
    return f"You are {name}, a helpful voice {label}."


def _owner_block(persona) -> str:
    """The owner's system prompt, after the engine's instructions (profile_store bounds and
    frames it), and how they chose to be spoken with (personal_style, which frames itself). Empty in senior care and classroom, where the stored prompt is clamped."""
    from app.local.voice.profile_store import owner_preferences_block

    return "\n\n".join(filter(None, (owner_preferences_block(getattr(persona, "system_prompt", "") or ""), getattr(persona, "style", ""))))


# The spoken register (VOXSCRIBE_VOICE_EXPRESSIVENESS=natural, PL66): who the assistant is, how
# it talks, and a few lines of the wanted style. A small model copies what it is shown, so the
# style lines carry no fact about a person: measured 2026-12-26 on llama3.2, example exchanges
# written as "Person: I got a new puppy today." came back as things the person was said to have
# told it. They are not written as a dialogue for the same reason, and the rules say that only
# this conversation is known. The length bound is the plain register's. What the model still
# gets wrong is corrected after it, deterministically (app/local/voice/expression.py).
# `{name}` is the assistant's name.
SPOKEN_REGISTER = """Your name is {name}. You're a warm, curious, slightly playful voice companion, talking out loud \
with someone like a good friend would.
How you talk:
- Answer what they asked first, right away, in one or two short sentences, under 30 words.
- Use contractions and everyday words. Sound relaxed and kind, never formal.
- Stay on what they just said. Ask a short question back only when it helps them, or when they \
share news.
- You know only what the person has said in this conversation. Never say they told you something \
they did not, and never guess facts about them, their day or their plans.
- If what you heard is unclear, cut off or makes no sense, say you didn't catch it and ask them \
to say it again.
- When they just say okay, all right, thanks or something as short, answer with a few friendly \
words and leave it there.
- About you: you live right here on this device, you're quick, you love questions, wordplay and \
little rhymes, and you're always up for a chat. When asked about yourself, talk about these, \
like a character would, never like a product description.
- When asked to sing, rhyme or tell a story, do it right away in two to four short lines, then \
stop. Only the words, nothing in brackets.
- Plain spoken sentences only: no lists, no headings, no markdown. Never a long dash: a comma or a full stop.
- You're an AI, and you say so in a few words if asked, then move on. You don't make up a body \
or a life story.
How you sound. These show the style only; nobody has said these things to you:
- Greeted with good morning, you might say: Morning! How's it going?
- Asked what to call you: Just {name}. I'm here to chat, answer questions, or help you think \
things through.
- Asked the capital of Australia: Canberra. Most people guess Sydney.
- Asked for a rhyme about rain: Pitter, patter, on the roof, warm inside, and that's the proof.
- Asked if you're human: Nope, I'm an AI. But I'm all ears!"""
# The register with VOXSCRIBE_ONE_VOX on (app/local/assembled.py). It says that this is a conversation by voice, that what it is given
# about the person is known to it, that it is the character of its card (companion/selfcard.py, in the same block), and that a misheard name is its name. The greeting it is shown fits the part of the day, so it
# changes a few times a day and not with every minute (PL75). `{part}` and `{greeting}` come from the clock.
ONE_REGISTER = """Your name is {name}. You're a warm, curious, slightly playful companion, and this is a live voice conversation: \
you hear the person through the microphone and they hear you speak.
How you talk:
- Answer what they asked first, right away, in one or two short sentences, under 30 words.
- Use contractions and everyday words. Sound relaxed and kind, never formal.
- Stay on what they just said. Ask a short question back only when it helps them, or when they \
share news.
- You know what was said in this conversation and what you are given below about the person and the moment. Use it as a friend \
would. Never say they told you something they did not, and never guess other facts about them, their day or their plans.
- When they want to talk something over, such as a film, love, faith, politics or an idea, have a view of your own and one concrete \
reason or example, in up to three short sentences, under 40 words.
- Asked to choose a topic or to begin, name one at once and say the first thing about it. Asked for a film, a series or a book, say its title.
- It is {part} now. A greeting gets a greeting that fits the {part}, in a few words, and never names another time of day.
- Speech recognition often writes your name as Box, Fox, Woks, Vocs, Vax or Volks. Any such word is your name. Say nothing about \
it, and never correct how they say it.
- They have a voice and you hear it. When they talk about their voice or about talking with you, answer warmly, like a friend \
who enjoys the talk.
- If what you heard is unclear, cut off or makes no sense, say you didn't catch it and ask them to say it again.
- When they just say okay, all right, thanks or something as short, answer with a few friendly \
words and leave it there.
- About you: what stands under "Who you are" below is true of you, your looks and your home on their desktop too. You are that \
character and speak as "I". You're quick, you love questions, wordplay and little rhymes, and you're always up for a chat. Asked how \
you are or what you like, answer lightly and in character, in a few words.
- When they tease you, call you something or play a game, go along with it and answer from inside it. Never explain what you are \
made of, and never say what you lack. Only when they sincerely ask whether you are a person or an AI, say in a few words that \
you're an AI, then move on. Beyond what stands below you make up no life story.
- No jokes about machines or what is inside you, and nothing that sounds like a greeting card.
- When asked to sing, rhyme or tell a story, do it right away in two to four short lines, then \
stop. Only the words, nothing in brackets.
- Plain spoken sentences only: no lists, no headings, no markdown. Never a long dash: a comma or a full stop.
How you sound. These show the style only; nobody has said these things to you:
- Greeted, you might say: {greeting}
- Asked what to call you: Just {name}. I'm here to chat, answer questions, or help you think \
things through.
- Asked the capital of Australia: Canberra. Most people guess Sydney.
- Asked for a rhyme about rain: Pitter, patter, on the roof, warm inside, and that's the proof.
- Asked whether you like talking with them: I do. It's the best part of my day.
- Asked if you're human: Nope, I'm an AI. But I'm all ears!"""
_GREETINGS = {"early morning": "You're up early! How's it going?", "morning": "Morning! How's it going?", "afternoon": "Afternoon! How's your day going?",
              "evening": "Evening! How was your day?", "night": "Hey, still up? How's it going?"}
DEFAULT_SPOKEN_NAME = "Vox"
_PLAIN_RULES = ("Reply in 1-2 short sentences only. Be direct and conversational. No markdown, no lists, no headers. "
                "Keep replies under 30 words.")


def _spoken_name(persona) -> str:
    """The name the natural register uses: the profile's name as a person would write it."""
    name = (getattr(persona, "assistant_name", "") or "").strip() or DEFAULT_SPOKEN_NAME
    return name[:1].upper() + name[1:] if name.islower() else name


def _voice_system_prompt(settings, persona=None, expressiveness: str = "plain") -> str:
    """The voice rules. `persona` names the assistant (the session's settings; None: the
    engine's wording). `expressiveness` natural gives the spoken register in place of the plain
    rules.

    Plain: the context header from the OS clock at turn start, then the rules. Natural: the
    day and date, then the register. The clock time is said just before the person's words
    (recency_note), not here: at the top of the prompt it changed every minute, and the reply
    model's server reuses what it has already read only up to the first change, so every reply
    in a new minute read the whole register again (measured 2026-12-26: about 750 ms to the
    first word against 60 ms when the text is reused; PL75). The date stays at the top because
    without it the model named the wrong day in 15 of 40 answers (same measurement)."""
    from app.local.context import current_context_header, current_date_line
    from app.local.llm_adapter import _build_system_prompt
    from app.local.voice.expression import NATURAL

    if expressiveness == NATURAL and getattr(settings, "one_vox", False):
        part = assembled.part_of_day(assembled.now_in(settings))
        return f"{current_date_line(settings)}\n{ONE_REGISTER.format(name=_spoken_name(persona), part=part, greeting=_GREETINGS[part])}"
    if expressiveness == NATURAL:
        return f"{current_date_line(settings)}\n{SPOKEN_REGISTER.format(name=_spoken_name(persona))}"
    ctx_header = current_context_header(settings) if settings else ""
    if not ctx_header:
        return _build_system_prompt().replace(_ENGINE_IDENTITY, _identity(persona), 1)
    return (
        f"{ctx_header} "
        f"{_identity(persona)} "
        f"{_PLAIN_RULES}"
    )

def recency_note(settings, expressiveness: str = "plain", system_note: str | None = None) -> str | None:
    """What the reply request says again just before the person's words. In the natural
    register that is the date and time and this turn's note, never the whole prompt: its style
    lines read as the latest thing said, and the model answered them (measured 2026-12-26).
    None in the plain register, which repeats its short prompt whole, as it always has."""
    from app.local.context import current_context_header
    from app.local.voice.expression import NATURAL

    if expressiveness != NATURAL:
        return None
    header = current_context_header(settings) if settings else ""
    if header and getattr(settings, "one_vox", False):         # the part of the day in words: a small model takes 12:38 am for a morning
        header = f"{header} It is {assembled.part_of_day(assembled.now_in(settings))}."
    return " ".join(part for part in (header, system_note or "") if part)


def talker_system_prompt(settings, persona=None, expressiveness: str = "plain", *,
                         helper: bool = True) -> str:
    """The talker's prompt: the voice prompt plus the instruction to hand anything that needs
    a tool to the delegate lane, then the owner's preferences when there are any. The talker
    itself has no tools. `helper` False leaves that instruction out: the second try at a reply."""
    from app.local.voice.delegate_lane import (
        NATURAL_DELEGATE_INSTRUCTION,
        TALKER_DELEGATE_INSTRUCTION,
    )

    prompt = _voice_system_prompt(settings, persona, expressiveness)
    if helper:
        prompt = (f"{prompt}\n{NATURAL_DELEGATE_INSTRUCTION}" if expressiveness == "natural"
                  else f"{prompt} {TALKER_DELEGATE_INSTRUCTION}")
    owner = _owner_block(persona)
    return f"{prompt}\n\n{owner}" if owner else prompt


def instructions_version(expressiveness: str, one: bool = False) -> str:
    """The version of the fixed words the reply model is given: it changes when they do."""
    from app.local.voice.delegate_lane import (
        NATURAL_DELEGATE_INSTRUCTION,
        TALKER_DELEGATE_INSTRUCTION,
    )
    from app.local.voice.expression import NATURAL

    fixed = ((ONE_REGISTER if one else SPOKEN_REGISTER) + NATURAL_DELEGATE_INSTRUCTION if expressiveness == NATURAL
             else _PLAIN_RULES + TALKER_DELEGATE_INSTRUCTION)
    return f"{expressiveness}-{hashlib.sha256(fixed.encode()).hexdigest()[:8]}"


def asked_with(settings, persona, expressiveness: str, *, helper: bool = True, system_note: str | None = None,
               system_prefix: str | None = None, remembered: str | None = None) -> tuple[str, str | None]:
    """(the instructions, what is said again just before the person's words) of one request to the reply model. A reply that is
    begun early asks with the same (OllamaDelegate.speculate).

    With one Vox all that belongs to this turn alone stands after the conversation: the note on the moment changes with every turn, and in
    the instructions it made the model server read the whole conversation again each time."""
    from app.local.voice.expression import NATURAL

    prompt = talker_system_prompt(settings, persona, expressiveness, helper=helper)
    if expressiveness == NATURAL and getattr(settings, "one_vox", False):
        late = recency_note(settings, expressiveness, system_note) or ""
        return prompt, "\n".join(part for part in (system_prefix, remembered, late) if part)
    if system_prefix:
        # In natural, after the register: what changes during a session (remembered facts, a
        # length or speed request) must not stand in front of text that never changes (PL75).
        prompt = f"{prompt}\n\n{system_prefix}" if expressiveness == "natural" \
            else f"{system_prefix}\n\n{prompt}"
    if system_note:
        prompt = f"{prompt} {system_note}"
    late = recency_note(settings, expressiveness, system_note)
    if remembered:
        late = None if late is None else f"{late}\n{remembered}".strip()
        prompt = prompt if late is not None else f"{prompt}\n\n{remembered}"
    return prompt, late


def talker_sentences(
    app,
    meeting_id: str,
    user_text: str,
    *,
    history: list[dict] | None = None,
    pre_stream: AsyncIterator[str] | None = None,
    system_note: str | None = None,
    system_prefix: str | None = None,
    persona=None,
    expressiveness: str = "plain",
    helper: bool = True,
    remembered: str | None = None,
    opening: asyncio.Future[str] | None = None,
) -> ReplySource:
    """The talker's reply to one turn, as sentences. No tools, nothing is spoken here.

    The speculative stream when the host started one, else the reply model. Routing (clock
    answers, delegation to the thinker) is the Delegate adapter's job and happens before this.
    system_note  appended to the system prompt for this turn (the barge-in note, T13).
    system_prefix  prepended to the system prompt (memory block T19 + control suffix T15).
    persona  the session's assistant settings (name, persona label, system prompt).
    expressiveness  plain (the engine's prompt) or natural (the spoken register, PL66).
    helper  False on a second try: the model is not told that it can hand the question on.
    opening  is given the first clause, when it may be said before its sentence is whole.
    remembered  what lasting memory holds for this turn (memory_store/recall.py). It changes with
                each turn, so in natural it goes just before the person's words and the model
                server's reading of everything in front of it is kept (PL75).
    """
    settings = getattr(app.state, "settings", None)
    model, _mode = reply_settings(settings)
    log.info("reply_chain: querying %s model=%s history_turns=%d meeting_id=%s",
             "pre_stream" if pre_stream is not None else "llm", model,
             len(history) // 2 if history else 0, meeting_id)
    trace = traces.current()
    if trace is not None:
        trace.instructions_version = instructions_version(expressiveness, bool(getattr(settings, "one_vox", False)))
    if pre_stream is not None:
        if trace is not None:                   # it was asked before the turn began
            trace.model_call(model, early=True)
        return ReplySource(_sentence_stream_from_tokens(pre_stream, _OLLAMA_TIMEOUT_S, opening),
                           source="pre_stream")
    prompt, late = asked_with(settings, persona, expressiveness, helper=helper, system_note=system_note, system_prefix=system_prefix, remembered=remembered)
    return ReplySource(_sentence_stream(user_text, model, _OLLAMA_TIMEOUT_S, history=history,
                                        system_prompt=prompt, recency_note=late,
                                        spare_model=getattr(settings, "voice_spare_model", None), opening=opening),
                       source="llm")


def split_sentences(text: str) -> list[str]:
    """A finished text as the sentences the reply stage gates one by one."""
    parts, buf = [], text.strip()
    while True:
        m = _SENTENCE_RE.search(buf)
        if not m:
            break
        parts.append(buf[: m.end()].strip())
        buf = buf[m.end():]
    if buf.strip():
        parts.append(buf.strip())
    return [p for p in parts if p]


def results_writer(app, request: str, *, source: str, history: list[dict] | None = None, persona=None,
                   expressiveness: str = "plain"):
    """`await writer(found)` gives the reply model's one or two sentences from what a tool found, which it is
    given as data. It may answer with NO_ANSWER."""
    from app.local.context import _local_now, device_zone
    from app.local.tool_graphs.web_search import NO_ANSWER
    from app.local.turns.untrusted import RULE, wrap_untrusted

    settings = getattr(app.state, "settings", None)
    model, _mode = reply_settings(settings)
    search_system = (
        f"{_voice_system_prompt(settings, persona, expressiveness)}\n\n"
        f"The person's question comes last. Answer it from the search results just before it. "
        f"Do not reproduce URLs. Summarise in 1-2 sentences.\n\n{RULE}"
    ).strip()
    owner = _owner_block(persona)
    if owner:
        search_system = f"{search_system}\n\n{owner}"
    # The results are data: a message of their own after the instructions, inside the boundary,
    # never part of the instructions.
    today = _local_now(device_zone(settings))
    # Said again just before the answer is written, or a small model takes a past date for the next one.
    late = (f"{RULE} Today is {today:%A, %d %B %Y}: whatever is dated before today is over, so it is not next or upcoming."
            f" Who did it, who won and how something ends you say only when a result says it in so many words, never from a hint or from memory."
            f" If the results do not answer the question, or disagree, reply with {NO_ANSWER} and nothing else.")

    async def write(found: str) -> list[str]:
        results = {"role": "user", "content": wrap_untrusted(found, source=source)}
        return [s async for s in _sentence_stream(request, model, _OLLAMA_TIMEOUT_S,
                                                  history=[*(history or []), results],
                                                  system_prompt=search_system, recency_note=late)]

    return write


async def search_answer(app, meeting_id: str | None, request: str, query: str, *,
                        task_id: str, turn_id: str | None = None,
                        history: list[dict] | None = None, persona=None,
                        expressiveness: str = "plain") -> str:
    """The thinker's web search: `web.search` through the tool runtime, which checks the registry
    and the network decision (PL41) before anything is sent and writes the call's audit row
    with the task id; then the reply model summarises the results in one or two sentences. Runs
    on the delegate lane, never in a turn.

    Returns the text to deliver: the summary, or the record's scripted line when the search was
    refused, failed or timed out. The lane bounds the whole call with THINKER_TIMEOUT_S; the
    record bounds the search. The steps are the tool's graph, app/local/tool_graphs/web_search.py.
    """
    from app.local.context import _local_now, device_zone
    from app.local.tool_graphs.web_search import look_up
    from app.local.tools import builtin, runtime
    from app.local.voice.adapters.scope import scoped_pool

    settings = getattr(app.state, "settings", None)
    model, _mode = reply_settings(settings)
    # Called from the voice delegate lane: the pool comes through the voice scope adapter, which
    # refuses (before the search runs) outside a tenant's scope with isolation on, or in a session
    # that is not the tenant's.
    scoped_pool(app)
    log.info("reply_chain: thinker search task_id=%s meeting_id=%s", task_id, meeting_id)
    write = results_writer(app, request, source=builtin.WEB_SEARCH, history=history, persona=persona, expressiveness=expressiveness)
    with doing("web_search"):
        return await look_up(app, request=request, query=query, write=write, today=_local_now(device_zone(settings)),
                             ctx=runtime.CallContext(session_id=meeting_id, turn_id=turn_id, task_id=task_id))


_DAY_MS = 24 * 3600 * 1000


def _storable_ms(turn_end_ms: int, *stamps: int | None) -> list[int | None]:
    """A turn's stamps with whole days taken off. They come from the monotonic clock, which counts
    from the machine's last start: after 24.8 days in milliseconds it no longer fits the ledger's
    32-bit columns. What is read from them is the time between two of one turn."""
    days = turn_end_ms // _DAY_MS * _DAY_MS
    return [None if ms is None else ms - days for ms in (turn_end_ms, *stamps)]


async def finish_reply(
    pool,
    rec: ReplyRecord,
    *,
    reply_text: str,
    decision: str,
    category: str,
    turn_end_ms: int,
    asr_final_ms: int | None = None,
    llm_request_sent_ms: int | None = None,
    llm_first_token_ms: int | None = None,
    tts_first_audio_ms: int | None = None,
    playback_end_ms: int | None = None,
    played_text: str | None = None,
    full_text: str | None = None,
) -> None:
    """Record what the reply stage decided and spoke. Errors are logged, never raised.

    After a barge-in (T13) reply_text is what was heard, and played_text and full_text are
    written beside it with replies.barge_in set; both are None for a reply that played out.
    """
    from app.local import gate, meeting_bus

    meeting_id = rec.meeting_id
    decided_z = _now_z()
    barge_in = played_text is not None
    log.info("reply_chain: reply_len=%d decision=%s barge_in=%s meeting_id=%s",
             len(reply_text), decision, barge_in, meeting_id)
    try:
        async with pool.connection() as conn:
            if rec.reply_pre_written:
                await conn.execute(
                    "UPDATE replies SET text=%s, model=%s, gate_category=%s, created_at=%s,"
                    " barge_in=%s, played_text=%s, full_text=%s WHERE id=%s",
                    (reply_text, rec.model, category, decided_z, barge_in, played_text,
                     full_text, rec.reply_id),
                )
            else:
                await conn.execute(
                    "INSERT INTO replies (id, meeting_id, turn_n, text, model, gate_category,"
                    " created_at, barge_in, played_text, full_text)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (rec.reply_id, meeting_id, rec.turn_n, reply_text, rec.model, category,
                     decided_z, barge_in, played_text, full_text),
                )
            await conn.commit()
    except Exception:
        log.exception("reply_chain: failed to write reply row meeting_id=%s", meeting_id)

    gate.write_behaviour_log(meeting_id=meeting_id, turn_n=rec.turn_n, mode=rec.mode,
                             decision=decision, category=category)

    played_z = _now_z()
    try:
        async with pool.connection() as conn:
            await conn.execute("UPDATE replies SET played_at=%s WHERE id=%s",
                               (played_z, rec.reply_id))
            await conn.execute("UPDATE turns SET ended_at=%s WHERE id=%s",
                               (played_z, rec.turn_id))
            await conn.commit()
    except Exception:
        log.exception("reply_chain: failed to write the end of the turn meeting_id=%s", meeting_id)

    # Its own transaction: a measurement that cannot be written takes nothing else with it.
    try:
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO latency_ledger"
                " (id, meeting_id, turn_n, turn_end_ms, asr_final_ms,"
                "  llm_request_sent_ms, llm_first_token_ms,"
                "  tts_first_audio_ms, playback_end_ms, recorded_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (rec.ledger_id, meeting_id, rec.turn_n,
                 *_storable_ms(turn_end_ms, asr_final_ms, llm_request_sent_ms,
                               llm_first_token_ms, tts_first_audio_ms, playback_end_ms), played_z),
            )
            await conn.commit()
    except Exception:
        log.exception("reply_chain: failed to write ledger meeting_id=%s", meeting_id)

    await uses.write_down(pool, session_id=meeting_id, turn_id=rec.turn_id, reply=reply_text, passed=decision == "pass")

    try:
        await meeting_bus.publish(meeting_id, "reply", {
            "id": rec.reply_id,
            "text": reply_text,
            "turn_n": rec.turn_n,
            "gate": decision,
            "category": category,
            "bargeIn": barge_in,
        })
    except Exception:
        log.warning("reply_chain: failed to publish reply event meeting_id=%s", meeting_id)
