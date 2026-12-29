# Reminders

## What it does

"Remind me tomorrow at eight in the evening to call the dentist", "what reminders do I have?", "cancel my
reminder to call the dentist". Personal, IdeaScribe and senior care. In classroom only timers exist.

## How it works

Rules do all of it; no model is asked. A matcher takes the turn, `spoken_time.py` reads the time and applies
corrections ("in two minutes, no, three"), and the reminder is read back. It is stored only when the next turn
says yes. A time that is missing, past or has two readings gets one question instead of a guess.

A scheduler sleeps until the next one is due. It says the reminder through the response gate, sends the
`reminder.due` event to the app, and marks the row. In quiet hours there is no sound. One that came due while
the engine was off is said once, as missed, if it is recent enough.

## Files

- `app/local/voice/reminder_dialog.py`: the matcher, the read-back and the answers
- `app/local/voice/spoken_time.py`: times and corrections; the forms it reads are listed at its top
- `app/local/voice/reminder_store.py`: the rows, in the table `reminders`
- `app/local/voice/due_scheduler.py`, `due_lines.py`: delivery
- `app/local/turns/due.py`: delivery to the voice client elsewhere that set the item: the event `reminder.line`,
  then `POST /v1/reminders/{id}/line`, once
- `app/local/routers/reminders.py`: `GET /v1/reminders`, `DELETE /v1/reminders/{id}`
- `app/local/tools/builtin.py`: the records `reminder.create`, `reminder.list`, `reminder.cancel`

## Inputs, outputs and limits

- `reminder.create`: `text`, at most 200 characters; `fire_at`, a UTC instant; `when`, the time in words;
  `time_zone`. Out: `reminder_id`.
- `reminder.list`: nothing in. Out: `count`.
- `reminder.cancel`: `reminder_id`, `when`, `text`. Out: `reminder_id`.
- At most a year ahead. No repeating reminders. Time limit: 2 s. A read-back waits 8 s for its yes.

## Permissions and what leaves the machine

No permission and no network. The words stay in the person's own schema. The audit row keeps the time, and a
digest and a length of the words; a log line holds neither. In senior care, a reminder whose words the gate
refuses is never offered.

## Settings and secrets

- `VOX_TIMEZONE`: the zone times are said in. Unset: the machine's.
- `VOXSCRIBE_REMINDER_MISSED_WINDOW_S`: how late a missed reminder is still said.
- `VOXSCRIBE_QUIET_HOURS_ENABLED`, `VOXSCRIBE_QUIET_HOURS_START`, `VOXSCRIBE_QUIET_HOURS_END`: quiet hours.
- No secret.

## Run it alone

A conversation in text, with a fake clock and store:

```bash
uv run --extra dev python - <<'EOF'
import asyncio
from app.local.voice.reminder_dialog import ReminderDialog
from tests.voice.unit.reminder_fakes import ZONE, FakeClock, FakeReminderStore
from tests.voice.unit.tool_fakes import ToolPool, load_profile, make_app

async def main():
    pool, heard = ToolPool(), []
    app = make_app(pool, profile=load_profile("personal"), vox_timezone=ZONE)
    dialog = ReminderDialog(app, FakeReminderStore(), clock=FakeClock())
    for n, words in enumerate(["remind me in two minutes, no, three minutes, to stretch", "yes",
                               "what reminders do I have?"]):
        reply = await dialog.handle(words, session_id="s1", turn_id=f"t{n}", history=heard)
        line = " ".join(reply.sentences)
        print(f"> {words}\n  {line}")
        heard += [{"role": "user", "content": words}, {"role": "assistant", "content": line}]
    print([(row["tool"], row["status"]) for row in pool.tool_calls])

asyncio.run(main())
EOF
```

## Test it

The last file needs the test database:

```bash
make test-db
uv run --extra dev pytest tests/voice/unit/test_reminder_dialog.py tests/voice/unit/test_spoken_time.py \
  tests/voice/unit/test_due_scheduler.py tests/test_reminders_db.py -q
```

## What goes wrong and how to tell

- `invalid_args` with `time:` and a reason: the time was not understood, and a question was asked.
- `declined`: no yes. The reason is `no`, `silence`, `corrected`, `unrelated` or `session_ended`. A read-back that
  was interrupted confirms nothing.
- `refused` with `gate_refused`: the gate would not say those words.
- Set but never heard: look at `status` in `reminders`. `pending` is waiting. `fired` with `spoken` false was not played
  to its end anywhere; `notification_tries` says which ways were tried and what came back (`app/local/outbox/`). `missed` came due while the engine was off.
- "I'm not sure that reminder was saved": the audit row could not be written, so nothing may claim it.

## Change or remove it

A new way to say a time goes into `spoken_time.py` with its tests, never into the dialog. A new line the assistant
says must pass the gate in every product. A database change is a new migration that only adds. To remove it, delete
the records, the `reminder` line in `TOOLS`, its intents in the dialog, the route, the tests and this page. Timers
share the dialog, the store and the scheduler, so those stay.
