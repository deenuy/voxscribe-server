"""Vox as a companion, brought together from the parts of the engine (VOX-PSN-010, VOX-AGT-024): companion/ holds the rules and imports nothing
of them.

    load(app)                   AboutMe: the name, the town, what they wrote about themselves, what they asked to have remembered, what they
                                are to Vox, how they like to be spoken with, and what they said lately
    speak(app, text, kind)      the answer to a question about the person, sentence by sentence. Who they are is said by code and at once;
                                a model words the rest from AboutMe, code checks it, and writes it when the check fails or time is up
    answer(...)                 the same as one text
    plan(app, text)             the plan for a reply (companion/planner.py) with their name, their settings and the mood that holds
    eased(app, text)            "ease up": the teasing stops for this session

No book, document or page is looked at, so there is no citation. The profile is held ready (memory_store/profile.py) and made again when
something about the person changes, so what was forgotten is gone from it. Where they live is the town and never an address.
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import AsyncIterator, Callable

from app.local import assembled, companion, tenancy
from app.local.companion import examples, guard, profile
from app.local.companion.profile import (
    IDENTITY,
    KNOWN,
    STYLE,
    SUMMARY,
    TALKED,
    TRAIT,
    WHERE,
    WORK,
    AboutMe,
    kind_of,
)
from app.local.companion.state import CHEEKY, state
from app.local.moods import service as moods

__all__ = ["KNOWN", "TRAIT", "answer", "denies", "eased", "kind_of", "load", "on", "plan", "settings", "speak"]
log = logging.getLogger("app.local.about_me")

LATELY_MIN, LATELY = 2 * 24 * 60, 6         # what was said in the last two days
SAID_CHARS = 160
CHAT_S, VOICE_S = 20.0, 2.6     # for the wording. By voice code speaks when the model is not there in time
WARM = 0.6                      # so that the same question does not get the same words
FRESH_S = 60.0
on, denies = assembled.on, guard.denies
_SET: dict[str | None, tuple[str, str, float]] = {}     # (what they are to Vox, teasing, when it was read)


async def settings(app) -> tuple[str, str]:
    """What they are to Vox, and how much it may tease. Held for a minute."""
    who = tenancy.current_tenant()
    held = _SET.get(who)
    if held is None or time.monotonic() - held[2] > FRESH_S:
        from app.local.personal_style.store import Styles
        try:
            s = await Styles.for_app(app).read()
            held = _SET[who] = (s.relationship, s.teasing, time.monotonic())
        except Exception as exc:  # noqa: BLE001 - a reply without it is still a reply
            log.warning("about_me: the settings could not be read error=%s", type(exc).__name__)
            held = held or ("", CHEEKY, 0.0)
    return held[0], held[1]


def changed() -> None:
    """The settings were saved: they are read again."""
    _SET.pop(tenancy.current_tenant(), None)


def _name(app) -> str:
    from app.local.memory_store import profile as core

    held = core.held(app)
    return held.name if held is not None else ""


def plan(app, text: str) -> companion.Plan:
    """By rule and from what is held: no database, no model."""
    _, teasing, _ = _SET.get(tenancy.current_tenant(), ("", CHEEKY, 0.0))
    _, note, now = moods.turn(app, "", text)
    return companion.plan(app, text, name=_name(app), teasing=teasing, focus=now is not None and now.mood == "focus", serious="serious matter" in (note or ""))


async def eased(app, text: str) -> list[str] | None:
    from app.local.companion.planner import eased as said

    line = said(text) if on(app) else None
    return None if line is None else [line]


def addressed(app, line: str) -> str:
    return guard.addressed(app, line, _name(app))


def _cut(text: str, most: int = SAID_CHARS) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= most else text[:most].rsplit(" ", 1)[0]


def described(style) -> str:
    """The settings under Personalize Vox as words."""
    from app.local.personal_style.words import STYLES

    def step(value: int, *words: str) -> str:
        return words[min(2, max(0, value))]
    said = [STYLES[style.style].removeprefix("Be ").rstrip(".")] if style.style in STYLES else []
    said += [step(style.warmth, "matter-of-fact", "friendly without fuss", "warm"), step(style.directness, "criticism put gently", "balanced feedback", "plain, direct feedback"),
             step(style.depth, "everyday words", "a normal level of detail", "expert to expert"), step(style.length, "short answers", "answers of a normal length", "longer answers with reasons")]
    said += ["short when spoken"] if style.voice_short else []
    said += ["listening first when something is hard"] if style.listen_first else []
    return "; ".join(said) + (f'. In their words: "{_cut(style.manner, 200)}"' if style.manner else ".")


async def load(app, *, lately: bool = False) -> AboutMe:
    """Each part by itself: one that cannot be read costs only itself."""
    from app.local.ask.store import AskStore
    from app.local.personal_style.store import Styles

    picture, style, rel, said = await assembled.assemble(app, assembled.TEXT), "", "", ()
    try:
        s = await Styles.for_app(app).read()
        style, rel = described(s), s.relationship
        _SET[tenancy.current_tenant()] = (rel, s.teasing, time.monotonic())
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("about_me: the style could not be read error=%s", type(exc).__name__)
    if lately:
        try:
            said = tuple(_cut(r["question"]) for r in await AskStore(app.state.store.pool).lately(LATELY_MIN, LATELY))
        except Exception as exc:  # noqa: BLE001 - see above
            log.warning("about_me: what was said lately could not be read error=%s", type(exc).__name__)
    return AboutMe(picture.name, rel, picture.place.split(",")[0].strip(), " ".join(picture.about.split()), picture.facts, style, said, picture.now)


async def _worded(app, me: AboutMe, text: str, kind: str, first: str, tease: bool, times: int, aloud: bool, passes: Callable[[str], bool]) -> str:
    """What follows the line about who they are, or the whole answer. Empty when neither the model nor code has anything true to add."""
    from app.local.agents.models import ModelFailed
    from app.local.ask import prompts
    from app.local.ask.models import TASK, Models
    from app.local.memory_store.recall import to_the_person

    plain, models, s, why = profile.by_code(me, kind, text, to_the_person), Models(app), state(), "offline"
    known, most = me.lines(kind), 1 if kind == IDENTITY else 4 if kind == SUMMARY else 2
    if not models.offline:
        like = examples.three("twist" if kind == IDENTITY else "work" if kind == WORK and tease else "", s)
        before = "; ".join(f'"{x}"' for x in dict.fromkeys(list(s.openers)[-4:]))
        ask = (f"FACTS\n{known}\nEND OF FACTS\n\n{profile.shape(kind, aloud=aloud, tease=tease, times=times)}{' It is heard and not read.' if aloud else ''}"
               + (f"\nThe manner only; these were said to somebody else, so none of their words may come back: {' / '.join(like)}" if like else "")
               + (f"\nSaid right before your words: {first}" if first else "") + (f"\nBegin in other words than: {before}" if before else "") + f"\nThey ask:\n{text}")
        for _ in range(1 if aloud else 2):
            try:
                reply = "".join([w async for w in models.stream("about_me", f"{prompts.get('about_me')}{TASK}{ask}", timeout_s=VOICE_S if aloud else CHAT_S, most=160, temperature=WARM, patient=False)])
            except ModelFailed as exc:
                why = exc.code
                break
            reply = " ".join(companion.state_sentences(reply.replace("**", "").strip().strip('"'))[:most])     # it likes to go on
            why = guard.fine(reply, known=f"{known} {first}", asked=text, name=me.name, most=most, joking=tease) or ("no_question" if kind == TRAIT and "?" not in reply and re.search(r"\b(?:haven't|not) told\b", reply) else "")
            if not why and kind != SUMMARY and companion.guard.grams(reply) and len(companion.guard.grams(reply) & set(s.phrases)) > 0.4 * len(companion.guard.grams(reply)):
                why = "again"
            if not why and first and re.search(rf"\bcompanion\b|\bbest friend\b|\b{re.escape(me.name)}\b", reply, re.I):
                why = "twice"                   # who they are was said by the line before
            if not why and like and guard.copied(reply, like):
                why = "copied"
            if not why and passes(reply):
                log.info("about_me: answered kind=%s by=model tease=%s", kind, tease)
                return reply
    log.info("about_me: answered kind=%s by=code why=%s", kind, why or "gate")
    return plain


async def speak(app, text: str, kind: str, *, aloud: bool = False, passes: Callable[[str], bool] = lambda _line: True) -> AsyncIterator[str]:
    """Sentence by sentence: the first one does not wait for a model."""
    s, rest = state(), kind in (IDENTITY, KNOWN)
    s.at, times = time.monotonic(), s.asked_again.get(IDENTITY, 0) + (1 if rest else 0)
    if rest:
        s.asked_again[IDENTITY] = times
    me = await load(app, lately=kind in (TALKED, WORK, IDENTITY, KNOWN))
    if kind == WHERE:
        pool = (f"{me.town}, last I checked.", f"You're in {me.town}.", f"Still {me.town}.") if me.town else ("You haven't told me yet. Which town is it?",)
        yield pool[len(s.openers) % len(pool)]
        return
    first = guard.identity(me.name, me.relationship) if rest and me.name else ""
    if first:
        yield first
    casual = kind not in (SUMMARY, TALKED, STYLE, TRAIT)
    tease = casual and (await settings(app))[1] != "off" and s.teasing != "off" and s.feeling not in ("tired", "distressed") and kind in (IDENTITY, WORK)
    reply = await _worded(app, me, text, kind, first, tease, times, aloud, passes)
    for sentence in companion.state_sentences(reply):
        yield sentence


async def answer(app, text: str, kind: str, *, aloud: bool = False, passes: Callable[[str], bool] = lambda _line: True) -> str:
    return " ".join([x async for x in speak(app, text, kind, aloud=aloud, passes=passes)])
