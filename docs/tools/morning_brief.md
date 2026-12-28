# Morning brief

## What it does

Says what matters today: "what's my brief?", "brief me", and "weekly review" for the last seven days. The app shows
the whole of it. It can be made every day at a set time. Personal only.

## How it works

The engine puts it together from records and from the sources that are connected. No model chooses, ranks or writes
a line, so it says nothing that is not in a record, and it works with every model stopped.

```
 shared memory: priorities, people, noise --+
 commitments, reminders, approvals, runs ---+--> brief.py: lines with points --> the three with the most are said
 calendar, mail, weather: sources.py -------+    triage.py: one level and one reason for a mail or an event
```

- A line has points: how late it is, the rank of the priority it is about, whether a person who matters is in it.
- What a sender writes about urgency or authority counts for nothing. Mail is data.
- Each source answers `ok`, `not_connected` or `failed`, so "nothing there" and "could not look" are never the same.
- Words from outside are cut, freed of addresses and numbers, and put to the response gate. A refused line is
  replaced by one that names only the kind and the hour.
- The due-item scheduler makes the brief at its time. Nothing is said then: the app gets `brief.ready`, and the next
  conversation is told once that it is ready.
- `watch.py` notices scheduled work that stopped, and the next brief says so, once. That, and what the agents
  finished, stays in the briefs of the day until one was heard (`heard_at`).

Mail is not connected yet. `sources.py` has the place for it, and `triage.py` the shape of a mail.

## Files

- `app/local/chief_of_staff/brief.py`: the lines, their points, the spoken version, the weekly review
- `app/local/chief_of_staff/triage.py`: levels and reasons
- `app/local/chief_of_staff/sources.py`: calendar, mail and weather
- `app/local/chief_of_staff/context.py`: priorities, people and noise, as facts in shared memory
- `app/local/chief_of_staff/schedule.py`, `watch.py`: when it is made, and noticing that work stopped
- `app/local/routers/brief.py`: `GET` and `POST /v1/brief`, `GET` and `PUT /v1/chief-of-staff/settings`
- `app/local/tools/builtin.py`: the record `brief.read`

## Inputs, outputs and limits

- `brief.read`: `kind`, `day` or `week`. Out: `said`, the spoken version, and `count`, how many lines there are.
- At most three things are said besides the first event. The aim is 75 words and the ceiling 225: 30 and 90 seconds.
- A source has 4 s, the whole call 8 s. Every question makes a new brief, so it knows what was just done.
- Five priorities, 25 people, 25 noise entries, 120 characters each. The 30 newest briefs of each kind are kept.

## Permissions and what leaves the machine

It needs none of its own. The calendar comes through [the calendar helper](apple-calendar-and-reminders.md) and the
weather through [the weather tool](weather.md), each with its own permission, network rule and audit row. Nothing
else leaves the machine. Lines are the person's data: they are in no log, event or audit row, and export and erase
cover them.

## Settings and secrets

- On or off, the time and the place for the weather are the person's, in the app. Off until they turn it on.
- `VOX_TIMEZONE`: the zone of the time and of "today". Unset: the machine's.
- `VOXSCRIBE_REMINDER_MISSED_WINDOW_S`: how late a brief that was missed is still made.
- No secret.

## Run it alone

An invented week, with no database and no model:

```bash
uv run python -m evals.chief_of_staff.run --misses
```

In an engine started as [this page](README.md) shows under "Debug a tool":

```bash
curl -s -X POST http://127.0.0.1:8123/v1/brief
```

## Test it

```bash
make test-db
uv run --extra dev pytest tests/chief_of_staff -q
```

With the embedding model running, this also measures how often the right remembered fact is among the first five:

```bash
uv run python -m evals.chief_of_staff.run --memory "${VOXSCRIBE_TEST_DATABASE_URL:-postgresql://localhost:5432/ideascribe_test}"
```

## What goes wrong and how to tell

- "Not connected: calendar": the helper is not installed, not allowed, or belongs to another person.
- "I couldn't read your calendar": it is set up and did not answer. The log has `brief: source=calendar failed`, or
  the row of `apple.calendar_events` has the code.
- An imported calendar file is not read. Its import drops the time zone, so its hours cannot be trusted.
- A priority does not lift a line: they must share a name, or half of the words that tell the priority apart.
- It was not made at its time: look at `last_day` in `chief_of_staff_settings` and at `scheduled_work`.

## Change or remove it

A new source goes into `SOURCES` and answers with a `Reading`. A new kind of line goes into `brief.py` with its
points, its neutral line and its place in `_ORDER`, and into `BriefLine` in the router. To have another scheduled job
watched, add it to `WATCHED` and call `watch.done()` where it ends. Score the invented week before and after. To
remove the tool, delete the record, the `brief` line in `TOOLS`, its route in `voice.py`, the router, the schedule in
`app.py`, the tests and this page.
