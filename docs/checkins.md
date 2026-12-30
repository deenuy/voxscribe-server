# Check-ins

About once an hour Vox looks in on the person with one or two warm sentences. Personal product only. Off in code
(`VOXSCRIBE_CHECKINS`), and then off for each person until they turn it on.

## The way of one check-in

```
due scheduler ── Keeper.due() ──> gate ──> compose ──> row in `checkins` ──> event `checkin.due` (identifier only)
                                   │                                              │
                                   └ not now: next try in 15 minutes              ├ a device: POST /{id}/shown   -> the words, shown beside the robot
                                                                                  ├ a device that cannot: POST /{id}/blocked -> next try in 15 minutes
                                                                                  └ the person: POST /{id}/reply good | help | later
```

| Part | File | What it does |
|---|---|---|
| When | `app/local/checkins/schedule.py` | A keeper of the due scheduler. The time of the next one is kept in `checkin_settings.next_due_at`, so a restart makes no second one and none is made up for. The interval has ten minutes more or less |
| Gate | `schedule.blocked_by` | Switched on and turned on, inside the hours, not put off, nobody speaks with Vox and nobody did in the last half hour, nothing in the calendar now or within ten minutes |
| Words | `app/local/checkins/compose.py` | One of seven manners, different from the last three. The spoken reply model writes within five seconds from the name, the time and how full the day is. Code checks the result. Otherwise a line from a fixed pool |
| One device | `store.show` | The first device that asks has it. Every other gets 409 |
| Aloud | `routers/notifications.py` | Only when the person chose it: the voice client asks for the words as for every line Vox says by itself, the gate decides, and it listens for an answer |
| Afterwards | `schedule.Keeper._settle` | Shown and not answered is ignored, unless the person wrote or spoke to Vox within a quarter of an hour. Two ignored in a row: half as often for the rest of the day |
| Context | `assembled._checked_in` | A check-in that was shown and not yet answered goes along as the last thing Vox said, so an answer by voice or in writing has it |

## What a check-in never holds

The model is given the person's name, the weekday, the part of the day, "busy" or "open" for the calendar, and whether the
person said today that they were under strain. It is given no memory, no calendar title, no mail and no name of another
person. A line with a digit, a word about health, money or mail, guilt, pressure or a remark about being an AI is not taken.

## Routes

`GET` and `PUT /v1/checkins/settings`, `POST /v1/checkins/preview`, `POST` and `DELETE /v1/checkins/snooze`,
`POST /v1/checkins/{id}/shown`, `POST /v1/checkins/{id}/blocked`, `POST /v1/checkins/{id}/reply`.

## Logs and events

Identifiers, the manner, who wrote it (model or pool) and the reason it stayed away, as codes. No word of a check-in.

## Quiet days

`app/local/checkins/quiet.py`, migration 066. A day is quiet when it is in a stretch the person set (`quiet_days`) or on a weekday they keep
free (`quiet_weekdays`), unless they said that day that they are back (`back_on`). Days are on the engine's clock (`VOX_TIMEZONE`, else the
machine's).

The gate asks this first and notes `reason=quiet_day`. The next try is then the first hour of the first day that is not quiet, so nothing
piles up. Check-ins stay away, and the morning brief is not made at its time and not offered (it can still be asked for).
Reminders, watches and routines are what the person set, and come as before.
