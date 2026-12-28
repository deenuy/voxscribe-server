# Commitments

## What it does

Keeps what the person promised and what they are waiting for. "I promised Sam I would send the slides by Friday",
"Sam owes me the contract", "remind me to follow up with Sam", "what did I promise Sam?", "what am I waiting for?",
"mark that done". Personal only.

## How it works

Rules do all of it; no model is asked. A sentence that is not clearly one of these matches nothing, and the turn
goes on: a missed promise costs less than one the person never made. What was noted is said back at once, so a
wrong one is heard and can be taken away on the screen.

```
 the person's words --> words.py --> commitment.note --> commitments.py --> table commitments
 a task the engine drafted from a recording --> a suggestion, until the person accepts it
```

Two states mean that it is in force: `open`, the person has to act; `waiting`, someone else has to. It ends as
`done` or `dropped`, and `closed_by` says how: `person`, or `evidence`. Evidence is something the engine can check
again, and today that is one thing: the task it came from is done. When the task is opened again, so is the
commitment. No mail, model or run closes one.

"Mark that done" means the one that was last said aloud, for ten minutes. When several were said, nothing changes
and the person is asked to name it. These words are asked before the reminder dialog, because "remind me to follow
up with Sam" has no time to be reminded at. With a clock time in it, it is a reminder.

## Files

- `app/local/chief_of_staff/words.py`: every phrase, and the days in them
- `app/local/chief_of_staff/commitments.py`: the rows and the only code that changes them
- `app/local/chief_of_staff/voice.py`: the matchers and executors the turn router takes
- `app/local/routers/commitments.py`: `GET`, `POST` and `PATCH /v1/commitments`
- `app/local/tools/builtin.py`: the records `commitment.note`, `commitment.list` and `commitment.close`

## Inputs, outputs and limits

- `commitment.note`: `words`, the sentence, at most 300 characters.
- `commitment.list`: `direction`, `i_owe` or `owed_to_me`; optional `person`. Three are said, then the number left.
- `commitment.close`: optional `which`, words that name it.
- Out of each: `said`, the line; the list also has `count`.
- One sentence at a time. A day, not an hour. A task older than 14 days suggests nothing. Time limit: 2 s.

## Permissions and what leaves the machine

No permission and no network. The words stay in the person's own schema, and export and erase cover them. The event
`commitment.changed` has an identifier and a state. The audit row keeps a digest and a length.

## Settings and secrets

- `VOX_TIMEZONE`: the zone days are worked out in. Unset: the machine's.
- No secret.

## Run it alone

What a sentence is taken for. No database:

```bash
uv run python - <<'EOF'
from datetime import datetime
from zoneinfo import ZoneInfo
from app.local.chief_of_staff.words import promise
zone = ZoneInfo("America/Toronto")
for said in ["I promised Sam I would send the slides by Friday", "Sam owes me the contract", "I owe you one"]:
    print(said, "->", promise(said, now=datetime.now(zone), tz=zone))
EOF
```

## Test it

The last line scores the phrases on invented sentences and names those that were taken wrongly:

```bash
make test-db
uv run --extra dev pytest tests/chief_of_staff/test_words.py tests/chief_of_staff/test_chief_of_staff.py -q
uv run python -m evals.chief_of_staff.run --misses
```

## What goes wrong and how to tell

- A promise was not noted: run it alone, as above. The rules leave out questions, denials, conditions, words about
  somebody else and figures of speech.
- `failed` with `none_meant` or `more_than_one`: "mark that done" had nothing, or too much, to point at.
- `closed_by` is `evidence` and the person did not close it: its task was marked done, on the Tasks screen.
- A suggestion the person refused came back: it cannot while its row is there. The row is kept, as `dropped`.

## Change or remove it

A new phrase goes into `words.py`, with a sentence that must match and one that must not in `test_words.py`. Before
you use a `held_out` sentence of `week.json` for that, move it to `dev` and write a new one. Other evidence goes into
`check_evidence`, and only if the engine can check it again. To remove the tool, delete the records, the
`commitment` line in `TOOLS`, its routes in `voice.py`, the router, the tests and this page. The brief reads the table.
