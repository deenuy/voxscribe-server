# Nudges

One useful next step at a good moment (VOX-AGT-025). Vox notices something by rule, tells it once, and offers one thing to do. Silence is the
default. Personal product only, off until switched on (`VOXSCRIBE_NUDGES`). With the switch on each kind comes until the person switches it off.

## The way of one nudge

```
due scheduler ── Keeper ──> detectors ──> row in `nudges` ──> gate ──> outbox ──> aloud | card on Home, with a banner | phone
 (every 5 min,              (rules)       (unique key)         │                       │
  or when one is due)                      │                   └ not now: again in     └ the person: do, later, dismiss, never
                                           └ little matters:     1 or 15 minutes, until its end
                                             the next brief
```

| Kind | When | Priority | Its one step |
|---|---|---|---|
| `meeting_soon` | ten minutes before an entry begins, with one line about it | 80 | a conversation about it |
| `time_to_leave` | ten minutes before the drive has to begin: start, less the drive, less five minutes, rounded down to five | 95 | said again when it is time |
| `conflict` | two entries of the next 48 hours overlap by five minutes or more | 70, or 40 when it is more than a day away | a conversation about both |
| `commitment_due` | a promise of the person's is due today, or late | 60 today, 65 up to three days late, 40 up to 14 days | marked as done, after a yes |

What is about one of the person's priorities gets 10 more, and what is about somebody who matters to them 5. Below 50 it waits for the brief.
All-day entries, what the person calls noise, and entries of five hours or more (a frame around the day) are left out.

## What holds it back

A day off, quiet hours, a mood without check-ins, a conversation with Vox in the last two minutes, a recording, an entry that runs now (an entry
called "focus time" says focus). A promise and an overlap also keep to the hours of the check-ins. At most four a day and an hour apart, counted
with the check-ins (`app/local/checkins/budget.py`), of which at most two are check-ins. "Time to leave" may go beyond that, and so may what the
person asked to hear again. A promise or an overlap waits when a meeting nudge comes within the hour. Past its end a nudge is dropped.

When it may be said aloud, the voice client on the person's Mac has the last word: a call or a conversation there is waited for, and with a locked
screen, or nobody there, it becomes a card.

## What is said, and where

- **Aloud** (off until the person turns it on), **on a banner and in the list**: no title, no name of another person, nothing about health or
  money. What an entry is comes from a short list of plain words ("your class", "your call"), else "your meeting" or "your appointment".
- **On the card** the entry or the promise has its name. It is the person's own page.
- **On a phone and a locked screen** only the kind: "A meeting starts soon."
- The sentences are templates. No model takes part.

## The drive

It comes from `app/local/places/travel.py` through one small module (`app/local/nudges/travel.py`). An engine without it says nothing about leaving.
The calendar gives no place, so an entry counts as somewhere to go only when its title names a saved place, or says what one is for ("gym") and
only one saved place is for that. Google is asked once for an entry, within three hours of its start, and at most once more shortly before it is
told. The minutes are held in memory and are in no row; the time to leave is kept.

## Answers

"Later": a meeting or leaving in five minutes, the others in three hours, when that is before its end. "Never" switches the kind off. The third
dismissal in a row halves how often that kind comes (`nudge_prefs.weight`); a step that was taken doubles it again, up to always. Aloud an answer
counts for two minutes, and a yes there changes no record. Marking a promise as done needs `confirmed`: without it the route answers 409 `needs_yes`.

## For the brief

`app.state.held_nudges.held()` gives what waits for the brief, `.briefed(ids)` says that it was told (`app/local/nudges/held.py`).

## Known limits

- A shared screen and the Mac's own Focus are not known to the engine. So a banner names no entry, and nothing is claimed about them.
- While one entry runs, nudges about the next are held. When they follow each other directly the second is not announced.
- The calendar does not say which entries were declined or do not block time. They count.
- The drive is always from home. Where the person is at that moment is not known.
- After a restart the minutes of a drive are not known until Google is asked again; then only the time to leave is said.
- Waiting replies, free blocks and errands are not built.

## Routes, logs, events

`GET /v1/nudges`, `GET` and `PUT /v1/nudges/settings`, `POST /v1/nudges/sample`, `POST /v1/nudges/{id}/respond`. The event `nudge.changed` and the
log hold identifiers, kinds and codes. The words of a row go after 30 days and the row after 90. Forgetting something takes a nudge with it.
