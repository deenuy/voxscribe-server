"""The brief and commitments in a turn: matched by rule (words.py), run as tools, so that each has its
audit row and its receipt, and answered with a line filled from stored rows. No model is asked.

    ROUTES      what the router's table takes (app/local/turns/local_tools.py), in this order:

        "I promised Sam I would send the slides by Friday"    commitment.note
        "remind me to follow up with Sam"                     the same; with a clock time it is a reminder
        "what did I promise Sam", "what am I waiting for"     commitment.list
        "mark that done", "mark the slides as done"           commitment.close
        "what's my brief", "weekly review"                    brief.read
        "tell me more", "what's first?", "skip email"         brief.read, within a few minutes of the brief
"""
from __future__ import annotations

from datetime import timedelta

from app.local import cards, reply_chain, tenancy
from app.local.chief_of_staff import brief, briefing, words
from app.local.chief_of_staff.commitments import I_OWE, Commitment, Commitments
from app.local.chief_of_staff.context import is_person
from app.local.chief_of_staff.store import DAY, ChiefStore
from app.local.tools import builtin
from app.local.tools.runtime import ToolFailed, ToolOutcome, ToolResult

MOST_SAID = 3
FOLLOWS_FOR = timedelta(minutes=3)          # how long "tell me more" is about the brief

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


def _told_lately(app) -> set[str] | None:
    """What the person skipped, when the brief was said a moment ago; None when it was not. Held in memory only."""
    at, skipped = getattr(app.state, "brief_told", {}).get(tenancy.current_tenant(), (None, None))
    return skipped if at is not None and brief.now_and_zone(app)[0] - at <= FOLLOWS_FOR else None


def _told_now(app, skipped: set[str] | None) -> None:
    """None: what was said last is not the day's brief, so nothing follows it."""
    held = getattr(app.state, "brief_told", None)
    if held is None:
        held = app.state.brief_told = {}
    if skipped is None:
        held.pop(tenancy.current_tenant(), None)
    else:
        held[tenancy.current_tenant()] = (brief.now_and_zone(app)[0], skipped)


def match_brief(app, text: str) -> dict | None:
    if kind := words.asks_brief(text):
        return {"kind": kind}
    part = words.follows_brief(text)
    return {"kind": DAY, "part": part} if part and _told_lately(app) is not None else None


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


async def _said_aloud(app, refs: set) -> None:
    """The promises among these were just said: "mark that done" means one of them."""
    commitments = Commitments.for_app(app)
    await commitments.said([c for c in await commitments.in_force() if c.id in refs])


async def _follow(app, part: str) -> ToolResult:
    """More about the brief that was just said: the stored one, not a new one."""
    skipped = _told_lately(app)
    last = await ChiefStore.for_app(app).latest(DAY)
    if skipped is None or last is None or "priorities" not in last.body:
        raise ToolFailed("no_brief")
    last = await brief.refresh(app, last)
    tz, top = brief.now_and_zone(app)[1], last.body["priorities"]
    if part == "no_mail":
        skipped, said = skipped | {brief.MAIL}, "All right, I'll leave email out."
    elif part == "first":
        said = briefing.first(last.body, tz)
        await _said_aloud(app, {p["ref"] for p in top[:1]})
    else:
        said = briefing.more(last.body, frozenset(skipped))
        await _said_aloud(app, {p["ref"] for p in top})
    _told_now(app, skipped)
    return ToolResult(fields={"said": said, "count": len(last.body["lines"])}, ref=last.id)


async def read(app, args: dict) -> ToolResult:
    if part := args.get("part"):
        return await _follow(app, part)
    # Always a new one: a promise may have been kept since the last.
    last = await brief.make(app, kind=args["kind"])
    await ChiefStore.for_app(app).heard(last.id)
    if last.kind == DAY:            # only the main thing is said, so only it can be "that"
        await _said_aloud(app, {p["ref"] for p in last.body["priorities"][:1]})
    else:
        await _said_aloud(app, {x["ref"] for x in last.body["lines"] if x["kind"] == brief.COMMITMENT and x["aloud"]})
    _told_now(app, set() if last.kind == DAY else None)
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
