"""One Vox on the spoken side (VOX-RPL, VOX-PSN): a voice turn is the same assistant as a typed question.

    words in    a misheard name of the assistant is the name (heard_name); nobody is corrected for how they say it
    who         the picture of the person and the moment that writing uses (app/local/assembled.py), read once for a session
    before      the last typed or spoken turns of the last hour go along as the conversation so far (history)
    after       a spoken session is a conversation of its own in the chat history, each turn marked as spoken (keep_later).
                It is written beside the turn, so nobody waits for it

Rules still answer what they always answered at once: the clock, the weather, reminders, the calendar. All of this only with
VOXSCRIBE_ONE_VOX on and in the personal product (assembled.on). No word of a turn goes to a log, an event or a trace. What is
said still passes the response gate, sentence by sentence, in the turn that says it.
"""
from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from app.local import assembled
from app.local.ask import aims
from app.local.ask.store import SPOKEN, AskStore
from app.local.personal_style import warmth

log = logging.getLogger("app.local.turns.one")

_FAREWELL_WHO = re.compile(r"[.!]\s*$")

# ── the name ─────────────────────────────────────────────────────────────────

# What a recogniser makes of "Vox". Only where a name stands: after a greeting, alone, or at the end after a comma.
ALIASES = ("box", "boxe", "woks", "wok's", "wox", "fox", "vocs", "voks", "vocks", "vax", "volks", "vogs", "vox's", "vokes", "bocks")
_ALIAS = "(?:" + "|".join(re.escape(a) for a in ALIASES) + ")"
_GREETED = re.compile(rf"^(\s*(?:(?:hey|hi|hello|hiya|yo|ok|okay|hey there|hi there|good (?:morning|afternoon|evening|night)|thanks|thank you|bye|goodbye|good ?night|so|well|and|please)[\s,]+)+){_ALIAS}\b", re.I)
_ALONE = re.compile(rf"^(\s*){_ALIAS}(?=\s*[,.!?]|\s*$)", re.I)
_AT_END = re.compile(rf"(,\s*){_ALIAS}(\s*[.!?]*\s*)$", re.I)


def heard_name(text: str, name: str = "Vox") -> str:
    """The words with the assistant's name where a misheard one stood. "Open the box" stays as it is."""
    text = _GREETED.sub(lambda m: f"{m.group(1)}{name}", text, count=1)
    text = _ALONE.sub(lambda m: f"{m.group(1)}{name}", text, count=1)
    return _AT_END.sub(lambda m: f"{m.group(1)}{name}{m.group(2)}", text, count=1)


def name_in(app, text: str, *, typed: bool = False) -> str:
    """The words of a turn as they are answered. What was typed is left as it was typed."""
    return text if typed or not assembled.on(app) else heard_name(text)


# ── the model's own slips ────────────────────────────────────────────────────

# A small model lectures about what it is, or corrects a name, whatever it is told. Such a sentence is left out; what else it said stands.
_LECTURE = re.compile(
    r"\b(?:as an ai\b|i(?:'m| am) (?:just |only )?an? (?:ai|artificial|language model|voice (?:companion|assistant)|virtual assistant|computer program)[^.?!]{0,60}"
    r"\b(?:so|and) i (?:don't|do not|can't|cannot)|i (?:don't|do not) (?:have|experience) (?:feelings|emotions|a body|ears|a voice)|i (?:can't|cannot|don't|do not) (?:actually |really )?(?:hear|feel)\b"
    r"|you (?:don't|do not) have (?:one|a voice) that i can hear|i(?:'m| am) not (?:able|capable) (?:of|to) (?:feel|hav)\w*)", re.I)
_CORRECTS = re.compile(rf"\bi(?:'m| am) not {_ALIAS}\b|\b(?:it's|it is|my name is|i'm|i am) vox,? not\b|\bnot {_ALIAS},? (?:but|i'm|i am|it's)\b", re.I)


def is_slip(sentence: str) -> bool:
    said = sentence.replace("’", "'")
    return _LECTURE.search(said) is not None or _CORRECTS.search(said) is not None


async def without_slips(sentences: AsyncIterator[str]) -> AsyncIterator[str]:
    async for sentence in sentences:
        if is_slip(sentence):
            log.info("one: a sentence of the reply model was left out")
            continue
        yield sentence


# ── a spoken session ─────────────────────────────────────────────────────────

@dataclass
class Spoken:
    """What one spoken session shares with writing."""
    thread: str | None = None                   # its conversation in the chat history, once a turn of it was kept
    known: assembled.Assembled | None = None    # read once, so that no turn waits for the profile
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _all(app) -> dict[str, Spoken]:
    found = getattr(app.state, "one_vox_sessions", None)
    if found is None:
        found = app.state.one_vox_sessions = {}
    return found


async def session(app, session_id: str) -> Spoken:
    """The session's picture of the person, and the turns that came before it: read once."""
    s = _all(app).setdefault(session_id, Spoken())
    async with s.lock:
        if s.known is None:
            s.known = await assembled.assemble(app, assembled.VOICE, recent_min=assembled.RECENT_MIN)
    return s


def closed(app, session_id: str) -> None:
    _all(app).pop(session_id, None)


async def history(app, session_id: str, own: list[dict] | None) -> list[dict] | None:
    """What the reply model is given as the conversation so far: the last typed or spoken turns before this session, then its own."""
    if not assembled.on(app):
        return own
    earlier = (await session(app, session_id)).known.earlier()
    return [*earlier, *(own or [])] or None


def farewell(app, session_id: str, line: str) -> str:
    """The farewell with the name: "Take care, Sam." As it was when there is no name or the switch is off."""
    s = _all(app).get(session_id) if assembled.on(app) else None
    name = s.known.name if s is not None and s.known is not None else ""
    return _FAREWELL_WHO.sub(lambda m: f", {name}{m.group(0).strip()}", line, count=1) if name else line


# ── what was said, in the chat history ───────────────────────────────────────

_TALK_CHECKS = {"answered": True, "claims": 0, "unsupported": [], "complete": True, "byCode": True}


def keep_later(app, session_id: str, text: str, said: str, model: str, *, wanted: bool) -> None:
    """The turn as a row of its conversation, written beside the turn: the person does not wait for it. Not for a turn that is
    no part of a conversation, such as "louder" or one that the gate answered. Started inside the turn, so it is in the person's scope."""
    if not wanted or not assembled.on(app) or not text.strip() or not said.strip():
        return
    jobs = getattr(app.state, "one_vox_jobs", None)
    if jobs is None:
        jobs = app.state.one_vox_jobs = set()
    job = asyncio.get_running_loop().create_task(_keep(app, session_id, text, said, model), name="one-vox-keep")
    jobs.add(job)
    job.add_done_callback(jobs.discard)


async def _keep(app, session_id: str, text: str, said: str, model: str) -> None:
    """A fault here costs the history one line and never the turn."""
    try:
        s = _all(app).setdefault(session_id, Spoken())
        store, run = AskStore(app.state.store.pool), str(uuid.uuid4())
        async with s.lock:              # one turn after the other, so that the second finds the conversation of the first
            thread, _, _ = await store.begin(run, text, s.thread, (), modality=SPOKEN)
            s.thread = s.thread or thread
        await store.way(run, aims.TALK, "")
        await store.save(run, {"answer": warmth.bare(said), "sources": [], "steps": [], "checks": _TALK_CHECKS, "gaps": [], "notices": [], "ms": 0}, model)
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("one: a spoken turn was not added to its conversation error=%s", type(exc).__name__)


async def settle(app) -> None:
    """Wait for rows still being written (shutdown and tests)."""
    while jobs := list(getattr(app.state, "one_vox_jobs", ())):
        await asyncio.gather(*jobs, return_exceptions=True)
        app.state.one_vox_jobs.difference_update(jobs)
