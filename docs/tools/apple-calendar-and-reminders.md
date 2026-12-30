# Apple Calendar and Reminders

## What it does

"What's on my calendar tomorrow?", "do I have any meetings this week?", "add dentist to my calendar on Friday
from two to three in the afternoon", "what's in my Apple Reminders?", "add milk to my Apple Reminders". Personal
and IdeaScribe. It can read, and add after a yes. It cannot change or delete anything.

A question about one's own days is heard however it is put: "what do I have tomorrow", "am I free on Friday", "when is my next
meeting", "remind me of my appointments next week". "Upcoming" is the next seven days.

Other than that, "Remind me" and "what reminders do I have?" are [the engine's own reminders](reminders.md), not this. Apple Reminders
is used when it is named, or for "my reminders list"; while the helper cannot be used, that phrase gets the engine's
own reminders.

## How it works

macOS gives calendar access to an app, after a question that somebody at the screen answers. The engine is a
background process, so a small app of its own holds the permission:

```
 the dialog, by rule      the tool runtime        the client          VoxScribe Calendar Helper
 apple_dialog.py    -->   runtime.py        -->   apple.py     -->    a Mac app started at sign-in
 days, times, title       yes, limits, row        one Unix socket     EventKit, permission, window
```

The engine opens the socket for each request and sends one line of JSON with a token it has just read from the
helper's folder. The helper answers with one line. The requests are fixed: `status`, `calendars`, `events`,
`reminder_lists`, `reminders`, `create_event`, `create_reminder`. The helper never asks for permission because the
engine asked for something; only the button in its window does.

Adding goes through a read-back that says the title, the time and the length, and the next turn's yes. The request
carries a key made from that read-back. The helper writes the key down before it creates the entry and its id after,
so the same key never makes a second one, and a creation that was cut short is reported as unknown.

In a voice turn a question is a local tool, one line in `LOCAL_TOOLS`. Adding is a dialog, which the turn router asks
before the reminder dialog, unless that one is waiting for an answer. "My reminders list" is answered by the dialog too,
since the reminder dialog would take it. When the reply model is given the conversation so far, what was read out is cut after "You have three events
tomorrow", so no title reaches a model.

## Files

- `app/local/voice/apple_dialog.py`: the matcher, days and times, the lines and the read-back
- `app/local/turns/local_tools.py`, `app/local/turns/router.py`: where a voice turn uses them
- `app/local/tools/apple.py`: the client, the executors, who may use it, and the codes
- `app/local/tool_pages/apple.py`: what its page shows: whether the helper is installed and runs, each permission, the next step
- `app/local/tools/builtin.py`: the records `apple.calendar_events`, `apple.reminders`, `apple.create_calendar_event`
  and `apple.create_reminder`
- `helper/Core/`: the wire format, the handler and the socket server, with no EventKit
- `helper/App/`: EventKit, the window and `Info.plist`
- `helper/build.sh`, `helper/install.sh`, `helper/uninstall.sh`; signing is in `helper/README.md`

## Inputs, outputs and limits

- `apple.calendar_events`: `start`, `end`, UTC instants. Out: `text`, one line per event; `result_count`; `more`, true
  when the helper had more than it sends. The caller also gets the events themselves.
- `apple.reminders`: nothing in. Out: the same three.
- `apple.create_calendar_event`: `title`; `start` and `end`, both UTC instants or both days, the end day not included;
  `when`, the time in words; `time_zone`. Out: `entry`, a digest of the new entry's id.
- `apple.create_reminder`: `title`, `when`, `time_zone`, and `due` when it has a time. Out: `entry`.
- At most 200 entries in an answer, 200 characters in a title, 35 days in a request to the helper, 16 KiB in a
  request and 1 MiB in an answer. Ten entries are said aloud, then how many are left. Time limit: 5 s. An event lasts
  an hour unless a length is said, and at most 24 hours.
- An all-day event is a day in every zone. Repeating events come as their occurrences. Cancelled events and invitations
  that were declined are left out. New entries go to the default calendar or list. Repeating entries are not made.

## Permissions and what leaves the machine

Full access to calendars, and full access to reminders, each given once in the helper's window. One is enough to use that
half. The engine and the helper send nothing off the machine. macOS itself syncs a calendar with the account it belongs
to, such as iCloud, so an entry that is added goes there as it would from the Calendar app.

The helper's folder, token and socket can be opened by this user only, and both sides check it. Another program of the
same user could still read the token: that risk is accepted for now (TC11 in the requirements).

Notes, attendees and meeting links never leave the helper. An entry carries its place only when the place is plain text: a link or a phone number is left out. It also carries three flags the calendar holds: `online` (a meeting link is in the entry), `recurring` and `tentative`. Titles are private and untrusted: the audit row of a read keeps the
times and a count, that of a write a digest of the title. The helper logs operations, codes and counts.

On an engine with sign-in, the helper still holds the calendars of one person, so everybody is refused until the
operator names that person's tenant.

## Settings and secrets

- `VOXSCRIBE_APPLE_HELPER_TENANT`: with sign-in configured, the schema name (`t_` and 24 characters) of the one tenant
  that may use the helper. Without sign-in it is not needed.
- `VOXSCRIBE_APPLE_CALENDARS_EXCLUDE`: names of calendars never to read out, with commas between them.
- `VOX_TIMEZONE`: the zone days and times are said in. Unset: the machine's.
- `HELPER_SIGN_IDENTITY`: for `helper/build.sh`, a signing certificate. Unset: ad hoc.
- No secret to set. The helper makes its token at every start, in `~/Library/Application Support/VoxScribe Calendar Helper`.

## Run it alone

Adding, in text, against a stand-in helper with made-up entries. It runs anywhere and touches no calendar:

```bash
uv run --extra dev python - <<'EOF'
import asyncio
from app.local.tools.runtime import CallContext
from app.local.turns import local_tools
from app.local.voice.apple_dialog import AppleDialog
from tests.voice.unit.apple_fakes import FakeHelper, event
from tests.voice.unit.reminder_fakes import ZONE, FakeClock
from tests.voice.unit.tool_fakes import ToolPool, load_profile, make_app

async def main():
    helper, pool, heard = await FakeHelper().start(), ToolPool(), []
    helper.events = [event("Dentist", "2026-11-20T20:00:00Z", "2026-11-20T21:00:00Z")]
    app = make_app(pool, profile=load_profile("personal"), vox_timezone=ZONE)
    app.state.apple_helper_dir, app.state.clock = helper.folder, FakeClock()
    dialog = AppleDialog(app)
    for n, words in enumerate(["add lunch with Sam to my calendar tomorrow at noon", "yes",
                               "add milk to my Apple Reminders", "no"]):
        reply = await dialog.handle(words, session_id="s1", turn_id=f"t{n}", history=heard)
        line = " ".join(reply.sentences)
        print(f"> {words}\n  {line}")
        heard += [{"role": "user", "content": words}, {"role": "assistant", "content": line}]
    ask, context = "what's on my calendar tomorrow", CallContext(session_id="s1", turn_id="t9")
    print(f"> {ask}\n ", " ".join(await local_tools.answer(app, *local_tools.find(app, ask), context, ask)))
    print([(row["tool"], row["status"]) for row in pool.tool_calls])
    await helper.close()

asyncio.run(main())
EOF
```

The helper's real socket server, on a Mac, with made-up entries and no EventKit:

```bash
helper/build.sh test
helper/build/helper-tests serve /tmp/vox_helper > /tmp/vox_helper.log &
sleep 1
uv run --extra dev python - <<'EOF'
import asyncio
from pathlib import Path
from app.local.tools import apple
print(asyncio.run(apple.status(Path("/tmp/vox_helper"))))
print(asyncio.run(apple.request("reminders", folder=Path("/tmp/vox_helper"))))
EOF
cat /tmp/vox_helper.log
pkill -f "helper-tests serve /tmp/vox_helper"
rm -r /tmp/vox_helper /tmp/vox_helper.log
```

The real helper, on the engine's Mac. `install.sh` starts the app but asks for nothing. **Opening the app and pressing
its button asks for permission**, so do that only on the Mac whose calendars the assistant should read:

```bash
helper/install.sh
open "$HOME/Applications/VoxScribe Calendar Helper.app"
```

What the helper is allowed, without reading anything:

```bash
uv run python -m app.local.tools.apple
```

It prints `granted`, `not_asked`, `denied`, `restricted` or `write_only` for each kind, or the code of the problem.

## Test it

No calendar, no permission question. The last file is skipped where there is no Swift compiler:

```bash
uv run --extra dev pytest tests/voice/unit/test_apple_client.py tests/voice/unit/test_apple_dialog.py \
  tests/test_apple_helper_swift.py -q
```

EventKit itself, the window and the permission question have no automatic test. After a change there, check on the
engine's Mac: ask about a day with an all-day event and a repeating one, add an event, and find it in Calendar.

## What goes wrong and how to tell

`error_code` in `tool_calls`, and `reasonCode` in `GET /v1/tools`:

- `helper_absent`: not installed, not running, or nobody is signed in at that Mac's screen. Look with
  `launchctl print gui/$(id -u)/com.voxscribe.calendar-helper`.
- `not_permitted`: press the button in the helper's window, or allow it in System Settings, Privacy and Security. After a
  rebuild with an ad hoc signature it has to be allowed again; `helper/README.md` says how to clear an old answer.
- `helper_untrusted`: the folder or token can be opened by others, or the token is refused. Start the helper again.
- `bad_answer`: the engine and the helper are of different versions. Install the helper from the same checkout.
- `outcome_unknown`: the entry may or may not exist. Look in Calendar before adding it again.
- `not_this_person`: sign-in is on, and the caller's tenant is not the one that was named.
- `no_default_list`: that Mac has no default calendar or list for new entries.
- `timeout`: the calendar store took more than 5 s, which can happen just after sign-in.
- `time:` and a reason: the day or time was not understood, and a question was asked.

The helper's own log, which holds operations, codes and counts:

```bash
log show --last 10m --predicate 'subsystem == "com.voxscribe.calendar-helper"'
```

## Change or remove it

A new phrase goes into the matcher in `apple_dialog.py` with a line in its tests, both for what it takes and for what it
leaves alone. A new request is a change to `helper/Core/Wire.swift`, `Handler.swift` and `apple.py` together; one that an
older helper would misread needs a new protocol version on both sides. Each change to the helper means a new build, and
the permission again unless it is signed with a lasting certificate.

`helper/uninstall.sh` removes the app, its start at sign-in, its folder and its permission. To remove the tool, do that,
then delete `helper/`, the two Python files, the records, their lines in `LOCAL_TOOLS` and in the router, the `apple` line in `TOOLS`, its state in
`app/local/tools/listing.py`, its profile in `app/local/tool_pages/`, the two settings, the tests and this page.
