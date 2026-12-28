"""The brief and commitments in a turn: matched by rule (words.py), run as tools, so that each has its
audit row and its receipt, and answered with a line filled from stored rows. No model is asked.

    ROUTES      what the router's table takes (app/local/turns/local_tools.py), in this order:

        "I promised Sam I would send the slides by Friday"    commitment.note
        "remind me to follow up with Sam"                     the same; with a clock time it is a reminder
        "what did I promise Sam", "what am I waiting for"     commitment.list
        "mark that done", "mark the slides as done"           commitment.close
        "what's my brief", "weekly review"                    brief.read
"""
from __future__ import annotations

from app.local import cards, reply_chain
from app.local.chief_of_staff import brief, words
from app.local.chief_of_staff.commitments import I_OWE, Commitment, Commitments
from app.local.chief_of_staff.context import is_person
from app.local.chief_of_staff.store import ChiefStore
from app.local.tools import builtin
from app.local.tools.runtime import ToolFailed, ToolOutcome, ToolResult

MOST_SAID = 3

NOTHING_OWED = "I have no promise of yours written down{who}."
NOTHING_AWAITED = "I have nothing written down that you're waiting for{who}."


# ── matchers ─────────────────────────────────────────────────────────────────


def match_note(app, text: str) -> dict | None:
    now, tz = brief.now_and_zone(app)
    if len(text) > builtin.MAX_SAID or words.promise(text, now=now, tz=tz) is None:
        return None
    return {"words": " ".join(text.split())}


def match_list(_app, text: str) -> dict | None:
    found = words.asks_commitments(text)
    if found is None:
        return None
    direction, person = found
    return {"direction": direction} | ({"person": person} if person else {})


def match_close(_app, text: str) -> dict | None:
    found = words.says_done(text)
    return None if found is None or len(found) > builtin.MAX_SAID else {"which": found} if found else {}


def match_brief(_app, text: str) -> dict | None:
    kind = words.asks_brief(text)
    return {"kind": kind} if kind else None


# ── what each does ───────────────────────────────────────────────────────────


def _today(app):
    now, tz = brief.now_and_zone(app)
    return now.astimezone(tz).date()


def _told(app, c: Commitment) -> str:
    due = brief.due_words(c.due_on, _today(app))
    return f"{brief.commitment_words(c)}{', ' + due if due else ''}"


async def note(app, args: dict) -> ToolResult:
    now, tz = brief.now_and_zone(app)
    said = words.promise(args["words"], now=now, tz=tz)
    if said is None:
        raise ToolFailed("not_a_commitment")
    kept = await Commitments.for_app(app).note(direction=said.direction, what=said.what, person=said.person,
                                               due_on=said.due_on)
    await Commitments.for_app(app).said([kept])
    lead = "Noted as yours" if kept.direction == I_OWE else "Noted that you're waiting"
    told = _told(app, kept)
    return ToolResult(fields={"said": f"{lead}. {told}."}, ref=kept.id)


async def list_(app, args: dict) -> ToolResult:
    store, person = Commitments.for_app(app), args.get("person")
    found = await store.in_force(args["direction"])
    if person:
        found = [c for c in found if (c.person and (is_person(person, c.person) or is_person(c.person, person)))
                 or (not c.person and is_person(person, c.what))]
    today = _today(app)
    cards.show(cards.Checklist(timeZone=str(brief.now_and_zone(app)[1]), more=len(found) > cards.MOST, items=[
        cards.ChecklistItem(title=c.what, due=c.due_on, overdue=c.days_late(today) > 0, list=c.person) for c in found[:cards.MOST]]), app)
    if not found:
        line = NOTHING_OWED if args["direction"] == I_OWE else NOTHING_AWAITED
        return ToolResult(fields={"said": line.format(who=f" for {person}" if person else ""), "count": 0})
    spoken = found[:MOST_SAID]
    await store.said(spoken)
    more = len(found) - len(spoken)
    lines = [f"{_told(app, c)}." for c in spoken] + ([f"And {brief.count_words(more, 'more', 'more')} on the screen."] if more else [])
    return ToolResult(fields={"said": " ".join(lines), "count": len(found)})


async def close(app, args: dict) -> ToolResult:
    store = Commitments.for_app(app)
    if "which" in args:
        meant = await store.matching(args["which"])
        if len(meant) == 1:
            meant = [await store.close(meant[0])]
    else:
        meant = await store.close_said()
    if len(meant) == 1 and not meant[0].active:
        return ToolResult(fields={"said": f"Marked as done: {brief.commitment_words(meant[0])}."}, ref=meant[0].id)
    # Nothing was closed: a failure, so that no receipt says that something was.
    raise ToolFailed("more_than_one" if meant else "none_meant")


async def read(app, args: dict) -> ToolResult:
    # Always a new one: a promise may have been kept since the last.
    last = await brief.make(app, kind=args["kind"])
    await ChiefStore.for_app(app).heard(last.id)
    said = [x["ref"] for x in last.body["lines"] if x["kind"] == brief.COMMITMENT and x["aloud"]]
    commitments = Commitments.for_app(app)
    await commitments.said([c for c in await commitments.in_force() if c.id in said])
    return ToolResult(fields={"said": last.spoken, "count": len(last.body["lines"])}, ref=last.id)


def sentences(_app, _text: str, outcome: ToolOutcome) -> list[str]:
    """The answer a sentence at a time, so that the gate decides each one alone."""
    return reply_chain.split_sentences(outcome.line)


# (the turn's route, the tool's record, the matcher, the executor)
ROUTES = (
    ("commitment", builtin.COMMITMENT_NOTE, match_note, note),
    ("commitment", builtin.COMMITMENT_LIST, match_list, list_),
    ("commitment", builtin.COMMITMENT_CLOSE, match_close, close),
    ("brief", builtin.BRIEF_READ, match_brief, read),
)
