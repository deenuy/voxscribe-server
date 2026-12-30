# Moods

How Vox speaks follows the person's day. Personal product only. Off in code (`VOXSCRIBE_MOODS`), and then the timetable
is off for each person until they turn it on. With no mood, Vox is as it always is.

A mood changes how something is said. No tool, gate, approval, search or check reads it.

## The parts

| Part | File | What it does |
|---|---|---|
| A mood | `app/local/moods/profiles.py` | The record, the nine that come with the engine, and `block()`: the lines a model is given, under 150 tokens, with an example line |
| Timetables | `app/local/moods/schedule.py` | Blocks by the minute they begin at. A block lasts until the next begins, so none overlaps and none is missing. Weekdays and weekends |
| What holds | `app/local/moods/resolve.py` | By code, the highest first: distress, the person's own choice, a serious matter, the timetable. Also the words by which the person changes it |
| Kept | `app/local/moods/store.py` | Migration 064: the settings, the moods the person changed or made, and each change they made, as codes |
| Asked by the engine | `app/local/moods/service.py` | `told` when a conversation begins, `turn` for each turn from what is held, `said` for a change by words, `for_checkin` |

## Where the lines go

```
a spoken conversation begins ── scope.session_settings ── style = ... + moods.told(voice)      read once, held per person
each spoken turn ───────────── router ── one.mooded ── moods.turn(style, words)                no database, no model
a typed question ───────────── ask/graph ── moods.told + moods.turn                            for an answer Vox writes itself
a check-in ─────────────────── checkins/schedule ── moods.for_checkin                          manner, how often, aloud or not
```

An answer written from sources has no mood: a small model that is told a manner there writes less of what the sources say.

## Rules that hold in every mood

- Upset or in distress: Comfort for that turn, and no banter. The safety rules are the gate's and are the same in every mood.
- Work, money, health, the law or a tool: a playful mood drops its banter for that answer, and Charm steps aside for Unwind.
- Charm holds only when the person allowed it. It writes no check-in, and in its hours a check-in is said aloud only when they allowed that.
- The person's own choice ends with the block it was made in, or after two hours.
- A change by the timetable holds from the next conversation on. A change by the person holds from the next sentence on.

## Routes

`GET /v1/moods`, `PUT /v1/moods/settings`, `POST /v1/moods/override`, `PUT` and `DELETE /v1/moods/profiles/{id}`,
`POST /v1/moods/{id}/preview`. Event `mood.changed` with the identifier, why it holds and how lively the robot moves.

## Logs and events

The identifier of a mood, why it holds and who changed it (screen, voice, typed). No word of the person or of Vox.
