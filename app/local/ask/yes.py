"""A yes or a no typed after an offer: a yes does what was offered, as pressing the card would (the owner, 2026-12-29).

    the last run of the conversation has one open card option, and nothing else waits -> yes presses it (the same row, the same act)
                                                                                 no    -> the card is put away
    no open offer, after a conversation's reply                                     -> the yes or no is answered as talk, with what came before
    no open offer, or several                                                       -> one line asks what is meant; no search
    a watch of the news that was read back (responsibilities/dialog.py)             -> goes there, like any other answer to it

Only what code put on a card counts. The words of an answer, a mail, a page or a book never make an offer. A calendar or reminder
that waits for its own approval is not approved by a typed yes: its button does that, as it did before.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from app.local.ask import aims
from app.local.ask.answer import actions
from app.local.ask.routines import propose
from app.local.ask.store import AskStore
from app.local.responsibilities.dialog import WatchDialog

SAY = "said"                # the act of a fixed line of ours: one run, no model and no search
YES_WORDS = frozenset({"yes", "yes please", "yeah", "yeah please", "yep", "yup", "sure", "sure please", "go ahead", "yes go ahead", "do it", "ok do it", "okay do it",
                       "yes do it", "please do", "please do it"})
NO_WORDS = frozenset({"no", "no thanks", "no thank you", "nope", "not now"})
# A bare "ok" or "okay" is left out: it is as often a thank you as a yes.
NOTHING_TO_SAY_YES_TO = "What should I say yes to?"
NOTHING_TO_SAY_NO_TO = "Okay."
WHICH = "Which one do you mean? Press the one you want on the card."
PUT_AWAY = "Okay, I've put it away."
APPROVE = "Press the button on the card to approve it. A typed yes does not add it."
NOT_ADDED = "Okay, I won't add it."
TAKEN = "That was answered already."


def said(text: str) -> str | None:
    """"yes" or "no" when the whole message is one of these words, else None."""
    words = " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())
    return "yes" if words in YES_WORDS else "no" if words in NO_WORDS else None


@dataclass(frozen=True)
class Reply:
    text: str       # the question as it is kept
    act: dict       # what the pressed option does, or SAY with the line that is said


def _line(text: str, line: str) -> Reply:
    return Reply(text, {"kind": SAY, "line": line})


async def reply(app, thread: str | None, text: str) -> Reply | None:
    """None when this is not a yes or a no, or when a plain question goes on as before."""
    kind = said(text)
    if kind is None or thread and WatchDialog.of(app).has_pending(f"ask:{thread}"):      # a watch was read back, or asks something else: the answer is its own
        return None
    store = AskStore(app.state.store.pool)
    runs = await store.thread(thread) if thread else []
    last = runs[-1] if runs else None
    card = last["card"] if last else None
    open_card = card is not None and card.get("chosen") is None and not card.get("dismissed")
    options = [o for o in (card["options"] if open_card else []) if o["act"].get("kind") != propose.NO]
    waiting = await store.waiting_actions(last["id"]) if last else []
    offers = len(options) + len(waiting)
    if offers == 0:
        if last is not None and last.get("intent") == aims.TALK:
            return Reply(text, {"kind": aims.TALK})     # Vox asked something in a conversation: the yes or no answers it, with what came before
        return _line(text, NOTHING_TO_SAY_YES_TO if kind == "yes" else NOTHING_TO_SAY_NO_TO)
    if offers > 1:
        return _line(text, WHICH)
    if waiting:
        if kind == "yes":
            return _line(text, APPROVE)
        await actions.decide(app, waiting[0]["id"], False)
        return _line(text, NOT_ADDED)
    if kind == "no":
        await store.dismiss(last["id"])
        return _line(text, PUT_AWAY)
    chosen = await store.pick(last["id"], options[0]["key"])
    if chosen is None:
        return _line(text, TAKEN)
    return Reply(chosen[0], chosen[1])


async def say(app, question, emit) -> dict:
    """A fixed line of ours, kept as a run of its own. Nothing is searched and no model is asked."""
    store, start = AskStore(app.state.store.pool), time.monotonic()
    line = question.act["line"]
    thread, _, _ = await store.begin(question.id, question.text, question.thread, ())
    emit({"type": "started", "id": question.id, "threadId": thread})
    checks = {"answered": True, "claims": 0, "supported": 0, "unsupported": [], "unsure": [], "complete": True, "leftOut": 0, "byCode": True, "gapsChecked": True, "unchecked": 0}
    result = {"id": question.id, "threadId": thread, "question": question.text, "answer": line, "sources": [], "steps": [], "checks": checks, "gaps": [], "notices": [],
              "ms": int((time.monotonic() - start) * 1000), "blocks": [], "followUps": [], "pages": [], "workId": None, "projectId": None, "agentId": None,
              "intent": None, "ack": None, "card": None, "routineId": None}
    await store.save(question.id, result, "")
    emit({"type": "done", **result})
    return result

