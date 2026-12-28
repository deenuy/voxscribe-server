"""The to-do app Things in a voice turn (VOX-TLS-029). Rules from end to end, like the calendar's dialog it extends.

    "what's in Things today", "what's on my to-do list tomorrow"      things.list
    "what are my subscriptions", "show my Shopping list in Things"    things.list, one project by its name
    "how much do my subscriptions cost"                               the same, and the prices in the titles summed
    "find passport in Things"                                         things.find
    "add buy milk to Things for tomorrow"                             things.add   ask

"Things" is a common word, so it counts only where the app can be meant: "in Things", "to my Things". A title is
text from outside: it is said and shown only after the gate let it through, and no model is given one.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, tzinfo

from app.local import cards
from app.local.devices import link
from app.local.tools import audit, builtin, things
from app.local.tools import runtime as tool_runtime
from app.local.tools.runtime import CallContext, ToolOutcome
from app.local.voice import apple_dialog as base
from app.local.voice import reminder_store as rs
from app.local.voice import spoken_time as st
from app.local.voice.reminder_dialog import _LEAD, DialogReply, _capital, _count

log = logging.getLogger("app.local.voice.things_dialog")

ROUTE = "things"
MAX_SPOKEN = 7
INTRO = "You have {count} in {where}."
NOTHING = "You have nothing in {where}."
AWAY_LINE = "I can't reach Things. It's on your Mac, and VoxScribe isn't open there."
STATE_LINES = {
    link.AWAY: AWAY_LINE,
    "not_installed": "Things isn't installed on your Mac.",
    "too_old": "Things on your Mac needs an update before I can use it.",
    "off": "Things doesn't let other apps in yet. In Things, open Settings, then Advanced, and allow AI apps on this Mac.",
    things.NO_SUCH_LIST: "I couldn't find that list in Things.",
}

_I = re.IGNORECASE
_AFTER = r"(?=\s*(?:$|[,.?!]|(?:for|today|tonight|tomorrow|this|next|on|at|that|under|about|due|on\s+my)\b))"
_IN_THINGS = re.compile(r"\s*\b(?:in|on|from|to|into|using|with)\s+(?:my\s+|the\s+)?things(?:\s*(?:3|three))?(?:\s+app)?" + _AFTER, _I)
_TODOS = re.compile(r"\bmy\s+to[\s-]?dos?(?:\s+list)?\b|\bmy\s+(?:tasks?|todo)\s+list\b", _I)
_ASKS = re.compile(_LEAD + r"(?:what(?:'?s|\s+is|\s+are|\s+do|\s+have)?|which|do\s+i\s+have|is\s+there|anything|show|read|tell\s+me|list|check|give\s+me|how\s+(?:much|many))\b", _I)
_ADDS = re.compile(_LEAD + r"(?:add|put|create|make|save|write)\b\s*", _I)
_FINDS = re.compile(_LEAD + r"(?:find|search\s+for|look\s+for|look\s+up)\s+(?P<words>.+)$", _I)
_REMIND = re.compile(_LEAD + r"remind\s+me\s+(?:to\s+|about\s+)?", _I)
_COST = re.compile(r"\bhow\s+much\b|\b(?:total|cost|costs|spend|spending|pay|paying)\b", _I)
_SUBSCRIPTIONS = re.compile(r"\b(?:my|our)\s+subscriptions?\b|\bsubscriptions?\s+(?:do|have)\s+i\b", _I)
_PROJECT = re.compile(r"\bmy\s+(?P<name>[\w][\w '&-]{0,60}?)\s+(?:list|project)\b", _I)
_WHICH = (("tomorrow", re.compile(r"\btomorrow\b", _I)), ("deadlines", re.compile(r"\b(?:deadlines?|due)\b", _I)),
          ("upcoming", re.compile(r"\b(?:upcoming|coming\s+up|this\s+week|next\s+week|planned)\b", _I)),
          ("someday", re.compile(r"\bsomeday\b", _I)), ("anytime", re.compile(r"\banytime\b", _I)),
          ("inbox", re.compile(r"\binbox\b", _I)), ("repeating", re.compile(r"\brepeat(?:s|ing)?\b", _I)))
_WHERE = {"today": "Things for today", "tomorrow": "Things for tomorrow", "upcoming": "Things coming up", "anytime": "Things for any time",
          "someday": "Things for someday", "inbox": "the inbox of Things", "deadlines": "Things with a deadline", "repeating": "Things that repeat"}
_RHYTHM = {None: "once", (1, "day"): "a day", (1, "week"): "a week", (1, "month"): "a month", (1, "year"): "a year"}


@dataclass(frozen=True)
class Request:
    tool: str
    args: dict
    cost: bool = False


def match(text: str) -> Request | None:
    """What a turn wants of Things, or None. "Add" is a request too, with no arguments yet."""
    named = _IN_THINGS.search(text) is not None
    if named and (_ADDS.match(text) or _REMIND.match(text)):
        return Request(builtin.THINGS_ADD, {})
    if named and (found := _FINDS.match(_IN_THINGS.sub("", text).strip(" ,.?!"))):
        return Request(builtin.THINGS_FIND, {"query": found["words"].strip()[:300]})
    if not _ASKS.match(text):
        return None
    cost = _COST.search(text) is not None
    if _SUBSCRIPTIONS.search(text):
        return Request(builtin.THINGS_LIST, {"project": "Subscriptions"}, cost)
    if not named and _TODOS.search(text) is None:
        return None
    if (project := _PROJECT.search(_IN_THINGS.sub("", text))) and not re.fullmatch(r"(?:to[\s-]?do|todo|tasks?)", project["name"], _I):
        return Request(builtin.THINGS_LIST, {"project": _capital(project["name"].strip())}, cost)
    return Request(builtin.THINGS_LIST, {"list": next((name for name, words in _WHICH if words.search(text)), "today")}, cost)


def parse_add(text: str, *, now: datetime, tz: tzinfo) -> base.Parsed:
    rest = base._plain_days(_IN_THINGS.sub("", text))
    draft = base.Draft(builtin.THINGS_ADD)
    rest = _ADDS.sub("", _REMIND.sub("", rest, count=1), count=1)
    found = st.parse_when(rest, now=now, tz=tz)
    if found.ok:
        return base._with_time(replace(draft, title=base.title_of(found.remainder)), found)
    day = st.parse_day_range(rest, now=now, tz=tz)
    if day is not None:                                     # a to-do for a day needs no time
        first, after = base._whole_days(day, tz)
        if after - first == timedelta(days=1):
            named = rest[:day.span[0]] + rest[day.span[1]:]
            return base._titled(replace(draft, title=base.title_of(named), days=(first, after)))
    return base._titled(replace(draft, title=base.title_of(rest)))


def _money(amount) -> str:
    whole, cents = divmod(int(amount * 100), 100)
    return f"${whole:,}" + (f".{cents:02d}" if cents else "")


def say_cost(todos: Sequence[things.Todo], where: str) -> tuple[str, ...]:
    sums, priced, total = things.costs(list(todos))
    if not priced:
        return (f"None of the {st.number_words(total)} in {where} has a price in its name.",) if total else (NOTHING.format(where=where),)
    order = sorted(sums, key=lambda k: (k is None, k and ("day", "week", "month", "year").index(k[1]), k and k[0]))
    parts = [f"{_money(sums[k])} {_RHYTHM.get(k) or f'every {st.number_words(k[0])} {k[1]}s'}" for k in order]
    joined = parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"
    left = "" if priced == total else f" {_capital(st.number_words(total - priced))} more {'has' if total - priced == 1 else 'have'} no price in the name."
    return (f"By the prices in their names, that's {joined}.{left}",)


class ThingsDialog(base.AppleDialog):
    """The read-back, the question for what is missing, the yes and the clock are the calendar dialog's."""

    def _reply(self, *sentences: str) -> DialogReply:
        return DialogReply(sentences, route=ROUTE)

    async def _fresh(self, text: str, ctx: CallContext) -> DialogReply | None:
        wanted = match(text)
        if wanted is None or wanted.tool != builtin.THINGS_ADD:
            return None                                     # a question is a local tool's (turns/local_tools.py)
        refused = await tool_runtime.preflight(self.app, wanted.tool, ctx)
        if refused is not None:
            return self._reply(refused.line)
        if st.is_recurring(text):
            await self._invalid(wanted.tool, ctx, "time:recurring")
            return self._reply(base.RECURRING_LINE)
        if (why := things.problem(self.app)) is not None:
            refused = await tool_runtime.record(self.app, wanted.tool, ctx, status=audit.REFUSED, reason=why)
            return self._reply(STATE_LINES.get(why, refused.spec.templates["failure"]))
        now, tz = self.now(), rs.zone(self.zone_name())
        return await self._next(parse_add(text, now=now, tz=tz), text, ctx, now, tz)

    def _args(self, draft: base.Draft, now: datetime, tz: tzinfo) -> dict | None:
        args = {"title": draft.title, "time_zone": self.zone_name()}
        if draft.days is not None:
            return {**args, "on": draft.days[0].isoformat(), "when": _capital(base._say_days(*draft.days, now, tz))}
        if draft.value is None:
            return {**args, "when": "With no day"}
        return {**args, "on": draft.value.instant.astimezone(tz).strftime("%Y-%m-%d@%H:%M"), "when": _capital(st.say_when(draft.value))}

    async def _answer(self, pending, text: str, ctx: CallContext, waited, now: datetime, tz: tzinfo) -> DialogReply | None:
        return None if match(text) is not None else await super()._answer(pending, text, ctx, waited, now, tz)

    async def _call(self, tool: str, args: dict, ctx: CallContext, key: str | None = None) -> ToolOutcome:
        return await tool_runtime.call(self.app, tool, args, ctx, things.executor(self.app, tool, key=key))

    @staticmethod
    def _line(outcome: ToolOutcome) -> str:
        return STATE_LINES.get(outcome.error_code or "", outcome.line)

    # ── reading ──

    def card(self, outcome: ToolOutcome, items: Sequence | None = None) -> cards.Checklist:
        items = self._sayable(outcome.items) if items is None else items
        today = self.now().astimezone(rs.zone(self.zone_name())).date()

        def due(t: things.Todo) -> date | None:
            return t.deadline or t.when
        return cards.Checklist(timeZone=self.zone_name(), more=outcome.result["more"] or len(items) > cards.MOST, items=[
            cards.ChecklistItem(title=t.title or base.NO_TITLE, due=due(t), overdue=bool(t.deadline and t.deadline < today),
                                list=self._name(t.project or ", ".join(t.tags))) for t in items[:cards.MOST]])

    def answer(self, text: str, outcome: ToolOutcome) -> list[str]:
        if not outcome.executed:
            return [self._line(outcome)]
        wanted = match(text)
        where = (f"your {self._name(wanted.args['project']) or 'list'} list" if "project" in wanted.args
                 else _WHERE.get(wanted.args.get("list"), "Things about that"))
        items = self._sayable(outcome.items)
        cards.show(self.card(outcome, items))
        if wanted.cost:
            return list(say_cost(items, where))
        if not items:
            return [NOTHING.format(where=where)]
        count = _count(len(items), "to-do")
        lines = [INTRO.format(count=base.AT_LEAST.format(count=count) if outcome.result["more"] else count, where=where)]
        lines += [f"{_capital(t.title or base.NO_TITLE)}." for t in items[:MAX_SPOKEN]]
        left = len(items) - MAX_SPOKEN
        return lines + ([base.AND_MORE.format(count=st.number_words(left))] if left > 0 else [])


# ── the questions, for turns/local_tools.py ──────────────────────────────────


def list_asked(_app, text: str) -> dict | None:
    wanted = match(text)
    return wanted.args if wanted is not None and wanted.tool == builtin.THINGS_LIST else None


def find_asked(_app, text: str) -> dict | None:
    wanted = match(text)
    return wanted.args if wanted is not None and wanted.tool == builtin.THINGS_FIND else None


def answer(app, text: str, outcome: ToolOutcome) -> list[str]:
    return ThingsDialog(app).answer(text, outcome)


def card_of(app, outcome: ToolOutcome) -> cards.Checklist:
    return ThingsDialog(app).card(outcome)
