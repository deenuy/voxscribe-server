"""Vox as a companion, brought together from the parts of the engine (VOX-PSN-010, VOX-AGT-024): companion/ holds the rules and imports nothing
of them.

    load(app)                   the context of a reply: AboutMe (the name, the town, what they wrote about themselves, what they asked to have
                                remembered, what they are to Vox, how they like to be spoken with, what they said lately) with the SelfCard
                                (who Vox is: companion/selfcard.py). One function, for every way a reply is made
    card(app)                   the SelfCard from what is held, with no database: for a spoken turn
    speak(app, text, kind)      the answer to a question about the person, sentence by sentence. In writing a model words it from AboutMe and
                                the card, code checks it, and writes it itself when the check fails or time is up. The first "who am I?"
                                of a conversation is a line of code, at once: it has one right answer. Spoken, who they are is always
                                said by code and at once, so that nobody waits for the first sound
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

from app.local import assembled, companion, dashes, tenancy
from app.local.companion import examples, guard, profile, selfcard
from app.local.companion.profile import (
    IDENTITY,
    KNOWN,
    SUMMARY,
    TALKED,
    TRAIT,
    WHERE,
    WORK,
    AboutMe,
    kind_of,
)
from app.local.companion.state import CHEEKY, counted, state
from app.local.moods import service as moods

__all__ = ["KNOWN", "TRAIT", "answer", "card", "changed", "denies", "eased", "kind_of", "load", "on", "plan", "settings", "speak"]
log = logging.getLogger("app.local.about_me")

LATELY_MIN, LATELY = 2 * 24 * 60, 9         # what was said in the last two days
SAID_CHARS = 160
CHAT_S, VOICE_S = 20.0, 2.6     # for the wording. By voice code speaks when the model is not there in time
WARM = 0.6                      # so that the same question does not get the same words
FRESH_S = 60.0
MOST_WORDS = 24                 # of an answer to "who am I?"
_WHO_AM_I = re.compile(r"\bwho (?:am i|i am)\b", re.I)
on, denies = assembled.on, guard.denies
_SET: dict[str | None, tuple[str, str, float]] = {}     # (what they are to Vox, teasing, when it was read)
_CARDS: dict[str | None, selfcard.SelfCard] = {}        # who Vox is for them, as it was read last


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
    """The settings were saved, or another character was chosen: they are read again."""
    _SET.pop(tenancy.current_tenant(), None)
    _CARDS.pop(tenancy.current_tenant(), None)


def card(app) -> selfcard.SelfCard:
    """Who Vox is for this person, from what is held: no database, so a spoken turn waits for nothing."""
    from app.local.memory_store import profile as core

    held = core.held(app)
    if held is not None and held.avatar:
        return held.card()
    return _CARDS.get(tenancy.current_tenant()) or selfcard.of(person=_name(app))


def _name(app) -> str:
    from app.local.memory_store import profile as core

    held = core.held(app)
    return held.name if held is not None else ""


def priority(app) -> tuple[str, int]:
    """(one project of the person that help can be tied to, how often help was tied to one in this conversation). The projects are the names
    in what they said they build. One that was not named lately comes first, and before Vox's own product another one. From what is held."""
    from app.local.memory_store import profile as core

    held, s = core.held(app), state()
    names = profile.projects((held.about, *(line for _, line in held.facts))) if held is not None else ()
    mine = card(app).product
    ranked = sorted(names, key=lambda n: (n in s.tied, n == mine))
    if not ranked:
        return "", len(s.tied)
    picked = len(s.tied)
    s.tied.append(ranked[0])
    return ranked[0], picked


def plan(app, text: str, *, aloud: bool = False) -> companion.Plan:
    """By rule and from what is held: no database, no model. `aloud`: the reply is spoken."""
    rel, teasing, _ = _SET.get(tenancy.current_tenant(), ("", CHEEKY, 0.0))
    _, note, now = moods.turn(app, "", text)
    return companion.plan(app, text, name=_name(app), teasing=teasing, focus=now is not None and now.mood == "focus", serious="serious matter" in (note or ""), rel=rel, card=card(app), aloud=aloud)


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
            said = tuple(_cut(r["question"]) for r in await AskStore(app.state.store.pool).lately(LATELY_MIN, LATELY) if len(r["question"].split()) > 3 and kind_of(r["question"]) != TALKED)     # "yes, help me" says nothing by itself
        except Exception as exc:  # noqa: BLE001 - see above
            log.warning("about_me: what was said lately could not be read error=%s", type(exc).__name__)
    if picture.avatar:
        _CARDS[tenancy.current_tenant()] = picture.card()
    return AboutMe(picture.name, rel, picture.place.split(",")[0].strip(), " ".join(picture.about.split()), picture.facts, style, said, picture.now)


async def _worded(app, me: AboutMe, text: str, kind: str, *, said: str, tease: bool, times: int, aloud: bool, passes: Callable[[str], bool]) -> str:
    """The answer in a model's words, checked; empty when it may not be said or did not come in time. `said`: what code said right before it."""
    from app.local.agents.models import ModelFailed
    from app.local.ask import prompts
    from app.local.ask.models import TASK, Models

    models, s, why = Models(app), state(), "offline"
    named = kind == KNOWN or times < 2 or re.search(r"\bname\b|\bwho am i\b", text, re.I) is not None
    known, most = me.lines(kind, frozenset(s.used)), 1 if said else 4 if kind == SUMMARY else 3 if kind == KNOWN else 2
    if models.offline:
        return ""
    like = examples.three("twist" if kind == IDENTITY else "work" if kind == WORK and tease else "", s)
    before = "; ".join(f'"{x}"' for x in dict.fromkeys(list(s.openers)[-5:]))
    wants = ("Who they are is said already, right before your words. Add ONE more short sentence of at most 14 words that follows on from it: at most two things, what they are building and what they are after. Do not say their name."
             if said and kind == KNOWN else "Who they are is said already, right before your words. Add ONE more short sentence of at most 12 words, like an afterthought. Do not say their name or who they are." if said
             else profile.shape(kind, aloud=aloud, tease=tease, times=times, named=named, rel=me.relationship))
    me_too = card(app)
    ask = (f"WHO YOU ARE\n{me_too.lines()}\nEND OF WHO YOU ARE\n\nFACTS\n{known}\nEND OF FACTS\n\n{wants}{' It is heard and not read.' if aloud else ''} {dashes.TOLD}"
           + (f"\nThe manner only; these were said to somebody else, so none of their words may come back: {' / '.join(like)}" if like else "")
           + (f"\nSaid right before your words: {said}" if said else "") + (f"\nBegin in other words than: {before}" if before else "") + f"\nThey ask:\n{text}")
    for again in range(1 if aloud else 2):
        try:
            once_more = "\nYour last try could not be said: it was too long, or it used words that are not yours. One short sentence of your own this time." if again else ""
            reply = "".join([w async for w in models.stream("about_me", f"{prompts.get('about_me')}{TASK}{ask}{once_more}", timeout_s=VOICE_S if aloud else CHAT_S, most=160, temperature=WARM, patient=False)])
        except ModelFailed as exc:
            why = exc.code
            break
        reply = " ".join(companion.state_sentences(dashes.plain(reply).replace("**", "").strip().strip('"'))[:most])      # it likes to go on
        if kind == IDENTITY and len(reply.split()) > MOST_WORDS:
            reply = companion.state_sentences(reply)[0]         # it went on after the answer: the answer alone is kept
        why = guard.fine(reply, known=f"{known} {said} {me.relationship} {me_too.name} {me_too.product} {me_too.kind} {me_too.look}", asked=text, name=me.name, most=most, joking=tease, named=named and not said and kind in (IDENTITY, KNOWN))
        why = why or guard.broke(reply, companion.Plan(companion.PLAIN, False, called=me.name, heard=text, card=me_too)) or ("of_itself" if kind in (IDENTITY, KNOWN) and guard.of_itself(reply, me_too) else "aside" if kind == IDENTITY and guard.about_them(reply, me.name) else "") or ("long" if kind == IDENTITY and len(reply.split()) > MOST_WORDS else "wrong_name" if me.name and guard.misnamed(reply, me.name) else "no_bond" if kind in (IDENTITY, KNOWN) and times < 2 and not said and not guard.bonded(reply)
                      else "again" if kind not in (SUMMARY, TALKED) and guard.repeats(reply) else "twice" if said and me.name in reply
                      else "copied" if like and (guard.copied(reply, like) or guard.borrowed(reply, like, f"{known} {text}")) else "no_question" if kind == TRAIT and "?" not in reply and re.search(r"\b(?:haven't|not) told\b", reply) else "")
        if not why and passes(reply):
            log.info("about_me: answered kind=%s by=model tease=%s times=%d", kind, tease, times)
            return reply
    log.info("about_me: answered kind=%s by=code why=%s times=%d", kind, why or "gate", times)
    return ""


async def speak(app, text: str, kind: str, *, aloud: bool = False, passes: Callable[[str], bool] = lambda _line: True, key: str = "") -> AsyncIterator[str]:
    """Sentence by sentence. Who they are is said by code, in one of many ways, so it is there at once. What Vox knows of them, what they work on
    and what was talked about is worded by a model and checked by code, which writes it itself when the model may not or cannot.
    `key`: the conversation. How often they asked who they are is counted in it, so another conversation begins anew."""
    from app.local.memory_store.recall import to_the_person

    s, who = state(), kind in (IDENTITY, KNOWN)
    s.at, times = time.monotonic(), s.asked_again.get((IDENTITY, key), 0) + (1 if who else 0)
    if who:
        s.asked_again[(IDENTITY, key)] = times
    me = await load(app, lately=kind in (TALKED, WORK, IDENTITY, KNOWN))
    if kind == WHERE:
        pool = (f"{me.town}, last I checked.", f"You're in {me.town}.", f"Still {me.town}.") if me.town else ("You haven't told me yet. Which town is it?",)
        yield next((x for x in pool if not guard.repeats(x)), pool[0])
        return
    level = (await settings(app))[1]
    tease = kind in (IDENTITY, WORK) and level != "off" and s.teasing != "off" and s.feeling not in ("tired", "distressed")
    named = kind == KNOWN or re.search(r"\bname\b|\bwho am i\b", text, re.I) is not None
    if kind == IDENTITY and me.name and not aloud and times == 1 and _WHO_AM_I.search(text):
        log.info("about_me: answered kind=%s by=rule times=%d", kind, times)       # the first "who am I?" has one right answer: it is not left to a model
        yield guard.identity(me.name, me.relationship, named=True)
        return
    if who and me.name and not aloud:            # in writing the model's own words are the answer, and a line of code is what is left when they may not be said
        reply = await _worded(app, me, text, kind, said="", tease=tease, times=times, aloud=False, passes=passes)
        fell, of = counted("identity", by_code=not reply)
        if not reply:
            log.info("companion: fallback what=identity fallbacks=%d of=%d", fell, of)
            reply = " ".join(filter(None, (guard.identity(me.name, me.relationship, again=times > 1, named=named), profile.by_code(me, kind, text, to_the_person) if kind == KNOWN and times < 2 else "")))
        for sentence in companion.state_sentences(reply):
            yield sentence
        return
    line = guard.identity(me.name, me.relationship, again=times > 1, named=named) if who and me.name else ""
    if line:
        yield line
        if kind == IDENTITY:
            return
    reply = await _worded(app, me, text, kind, said=line, tease=tease, times=times, aloud=aloud, passes=passes)
    if kind not in (IDENTITY, KNOWN):
        fell, of = counted(f"about_{kind}", by_code=not reply)
        if not reply:
            log.info("companion: fallback what=about_%s fallbacks=%d of=%d", kind, fell, of)
    if not reply:
        reply = profile.by_code(me, kind, text, to_the_person)
    for sentence in companion.state_sentences(reply):
        yield sentence


async def answer(app, text: str, kind: str, *, aloud: bool = False, passes: Callable[[str], bool] = lambda _line: True, key: str = "") -> str:
    return " ".join([x async for x in speak(app, text, kind, aloud=aloud, passes=passes, key=key)])
