"""Whether Ask says its opener and its closer, and what it says (VOX-PSN-006). The words are fixed templates in personal_style/warmth.py.

Nothing is said with the engine's switch off (VOXSCRIBE_WARMTH), outside the personal product, when the person chose no greeting, for
words about something hard (talk.in_danger), and for a greeting or a feeling: the reply itself answers those. Light says the opener. Warm also says the closer, and only
when a card with one offer, or a waiting calendar action, stands behind it. The name comes from the settings, at most once in an answer.
"""
from __future__ import annotations

from app.local.ask import aims, talk
from app.local.ask.routines import propose
from app.local.ask.store import AskStore
from app.local.personal_style import warmth
from app.local.personal_style.store import Styles, name_of, switched_on
from app.local.personal_style.words import Style
from app.local.tools import builtin

KIND = {aims.LOOKUP: "lookup", aims.RESEARCH: "research", aims.GOAL: "goal", aims.DRAFT: "draft", aims.ROUTINE: "routine", aims.WORK: "work", aims.ACTION: "action",
        aims.TALK: "talk"}
OFFER = {aims.RESEARCH: "research", aims.ROUTINE: "routine", propose.YES: "routine"}


async def _chosen(app):
    """The person's style, when a greeting was chosen and the engine has it on; else None. Nothing is read when it is off."""
    if not switched_on(app):
        return None
    s = await Styles.for_app(app).read()
    return s if s.greetings != "off" else None


async def _name(app, s) -> str:
    if not s.use_name:
        return ""
    return warmth.clean_name(s.preferred_name) or warmth.clean_name(await name_of(app))


async def _turn(store: AskStore, thread: str, run: str) -> int:
    """The place of this question in its conversation, counted from 0: the same template is not used again within three turns."""
    runs = await store.thread(thread)
    return next((i for i, r in enumerate(runs) if r["id"] == run), len(runs))


async def opener(app, run: str, thread: str, intent: str, text: str) -> str:
    """What is said before the work of a question begins, or empty."""
    s = await _chosen(app)
    if s is None or talk.in_danger(text) or intent not in KIND or (intent == aims.TALK and not talk.is_news(text)):
        return ""
    return warmth.opener(KIND[intent], await _turn(AskStore(app.state.store.pool), thread, run), await _name(app, s))


async def closer(app, run: str, result: dict) -> str:
    """What follows a checked answer as its own block, or empty. Only with a card or a waiting calendar action behind it (VOX-PSN-006)."""
    s = await _chosen(app)
    if s is None or s.greetings != "warm" or not (result.get("checks") or {}).get("answered") or result.get("intent") == aims.TALK:
        return ""
    store = AskStore(app.state.store.pool)
    kept = await store.run(run)
    kind = kept and await _offer(store, run, kept["card"])
    if not kind:
        return ""
    line = warmth.closer(kind, await _turn(store, kept["threadId"], run))
    if line:
        await store.put_closer(run, line)
    return line


async def _offer(store: AskStore, run: str, card: dict | None) -> str | None:
    if any(w["tool"] == builtin.APPLE_CREATE_EVENT for w in await store.waiting_actions(run)):
        return "calendar"
    if card is None or card.get("chosen") is not None or card.get("dismissed"):
        return None
    options = [o for o in card["options"] if o["act"].get("kind") != propose.NO]
    return OFFER.get(options[0]["act"].get("kind")) if len(options) == 1 else None


async def preview(app, s: Style) -> tuple[str, str]:
    """(opener, closer) of the Personalize page's "Try a conversation": the words that the draft would say, in text. Nothing is kept."""
    if not switched_on(app) or s.greetings == "off":
        return "", ""
    name = "" if not s.use_name else warmth.clean_name(s.preferred_name) or warmth.clean_name(await name_of(app))
    return warmth.opener("lookup", 0, name), (warmth.closer("research", 0) if s.greetings == "warm" else "")
