# Timers

## What it does

"Set a timer for ten minutes", "how long is left on my timer?", "cancel the timer". All four products. It is the
only tool in classroom.

## How it works

The same rules, store and scheduler as [reminders](reminders.md), with one difference: a timer starts at once and
is announced ("Ten minute timer, starting now."), because "cancel the timer" undoes it. A timer is a row in the
engine's table, not the operating system's clock app, so it can be read, cancelled and said through the gate.

## Files

- `app/local/voice/reminder_dialog.py`: the matcher and the answers
- `app/local/voice/spoken_time.py`: `parse_duration()` and the words for a length
- `app/local/voice/reminder_store.py`: the rows, `kind` is `timer`
- `app/local/voice/due_scheduler.py`: delivery
- `app/local/turns/due.py`: delivery to the voice client elsewhere that set the timer (see reminders.md)
- `app/local/routers/reminders.py`: lists and cancels timers too
- `app/local/tools/builtin.py`: the records `timer.start`, `timer.status`, `timer.cancel`

## Inputs, outputs and limits

- `timer.start`: `duration_s`, 1 second to 24 hours; `fire_at`; `length`, in words; `time_zone`. Out: `timer_id`.
- `timer.status`: nothing in. Out: `count`.
- `timer.cancel`: `timer_id`, `length`. Out: `timer_id`.
- Time limit: 2 s.

## Permissions and what leaves the machine

No permission and no network. A timer holds no words of the person's, so the audit row keeps its length and time as
they are.

## Settings and secrets

The same as [reminders](reminders.md). No secret.

## Run it alone

```bash
uv run --extra dev python - <<'EOF'
import asyncio
from app.local.voice.reminder_dialog import ReminderDialog
from tests.voice.unit.reminder_fakes import ZONE, FakeClock, FakeReminderStore
from tests.voice.unit.tool_fakes import ToolPool, load_profile, make_app

async def main():
    pool, clock = ToolPool(), FakeClock()
    app = make_app(pool, profile=load_profile("classroom"), vox_timezone=ZONE)
    dialog = ReminderDialog(app, FakeReminderStore(), clock=clock)
    for n, words in enumerate(["set a timer for ten minutes", "how long is left on my timer?",
                               "cancel the timer"]):
        reply = await dialog.handle(words, session_id="s1", turn_id=f"t{n}")
        print(f"> {words}\n  {' '.join(reply.sentences)}")
        clock.advance(seconds=60)
    print([(row["tool"], row["status"]) for row in pool.tool_calls])

asyncio.run(main())
EOF
```

## Test it

```bash
uv run --extra dev pytest tests/voice/unit/test_reminder_dialog.py tests/voice/unit/test_due_scheduler.py -q
```

## What goes wrong and how to tell

- `invalid_args` with `time:` and a reason: no length was understood, or it was zero or over 24 hours.
- "I'm not sure that timer started": the audit row could not be written.
- It ran out in silence: see "Set but never heard" in [reminders](reminders.md).
- It ran out late: nothing fires while the engine is off or the machine sleeps. It is delivered at the next start or
  wake.

## Change or remove it

Keep `announce`: a product profile may raise it to `ask`, and nothing may lower it to silence. To remove it, delete
the records, the `timer` line in `TOOLS`, its intents in the dialog, the tests and this page.
