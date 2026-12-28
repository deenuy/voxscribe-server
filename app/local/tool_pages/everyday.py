"""The tools the engine does itself."""
from __future__ import annotations

from app.local.tool_pages.contracts import Example, Profile, Verified, used
from app.local.tools import builtin as b
from app.local.tools import calc, runtime
from app.local.tools.runtime import CallContext

_SUM = "18% of 240"


async def _work_it_out(app) -> list[Verified]:
    call = runtime.call(app, b.CALC, {"expression": _SUM}, CallContext(session_id=None, turn_id=None), calc.execute)
    return [await used("Calculator", call, lambda out: out.line)]


PROFILES = (
    Profile("calculator", {b.CALC: "Work out a sum"}, "Vox works sums out by rule, never by guessing.",
            (Example("What is 18 percent of 240?"), Example("What is 96 divided by 8?")), verify=_work_it_out, asks=_SUM),
    Profile("reminders", {b.REMINDER_CREATE: "Set a reminder", b.REMINDER_LIST: "Read your reminders", b.REMINDER_CANCEL: "Cancel a reminder"},
            "These are Vox's own reminders. Apple Reminders is a tool of its own.",
            (Example("What reminders do I have?"), Example("Remind me tomorrow at nine in the morning to water the plants", "ask"))),
    Profile("timers", {b.TIMER_START: "Start a timer", b.TIMER_STATUS: "Say how long is left", b.TIMER_CANCEL: "Cancel a timer"},
            "A timer is forgotten once it has rung.",
            (Example("How much time is left on my timer?"), Example("Set a timer for one minute", "does"))),
    Profile("memory", {b.MEMORY_REMEMBER: "Remember something", b.MEMORY_RECALL: "Look up what you told it",
                       b.MEMORY_CORRECT: "Correct what it remembers", b.MEMORY_FORGET: "Forget something"},
            "Vox remembers only what you ask it to. The Memory page shows it all, and you can remove any of it there.",
            (Example("What do you remember about me?"), Example("Remember that I like short answers", "does"))),
    Profile("commitments", {b.COMMITMENT_NOTE: "Write down a promise", b.COMMITMENT_LIST: "Read your promises",
                            b.COMMITMENT_CLOSE: "Mark one as done"},
            "Vox never writes to the people named in them.", (Example("What did I promise?"), Example("What am I waiting for?"))),
    Profile("morning_brief", {b.BRIEF_READ: "Read today's brief or the weekly review"},
            "It is put together by rule from what you already have. No model chooses what matters.",
            (Example("What's my brief?"), Example("Weekly review"))),
)
