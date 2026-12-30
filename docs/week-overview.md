# The week overview

How the coming days look (VOX-ANS-008). It answers "How does my upcoming week look?" and its casual forms, by voice and in chat, from the same facts. It only reads the calendar. Code computes every number, time and day; the spoken lines are filled from a template.

Code: `app/local/week/` (ranges, overview, speech, travel, route, chat). The voice rule is a local tool in `app/local/turns/local_tools.py` (route `week`). The chat rule is in the Ask graph (`app/local/ask/graph.py`), after the existing rules and before the model.

## Ranges (in the device's zone)

| Words | Range |
|---|---|
| "upcoming week", "next 7 days" | the next seven days, from now |
| "next week", "coming week" | the coming Monday to the Sunday after it |
| "this week", "my week" | now, through Sunday |
| "the week after", "what about Thursday" | follow-ups: the span of the last answer |

The answer says which range it used. Wall-clock arithmetic keeps a day's hours across a change of the clock.

## Facts (overview.build)

- Events come from the existing read, `apple.calendar_events` (the helper). The helper expands repeating events and leaves out cancelled and declined ones. Here, an entry in two calendars with the same title and times counts once.
- Booked hours count time once where entries overlap. All-day entries are listed but add no hours. Arithmetic is done in UTC.
- Load: light, moderate or busy, from booked hours scaled to seven days (under 6 light, 20 or more busy).
- Busiest and lightest day: most and least booked hours in the span; ties go to the earlier day.
- Clashes: overlapping entries, and in-person entries with too little time for the trip (only when a trip time is known).
- Free blocks: at least 90 minutes inside 09:00 to 17:00 on each day.
- Highlights: up to three, clashes first, then in-person entries, then one-off entries in time order, and routine entries last. A title at the same time of day on two or more days is a routine.
- Status: `ok`, `empty`, `partial` (the helper sent a truncated list) or `unavailable` (the calendar could not be read; nothing is said to be free).

## Travel

Only in-person entries get travel from home, through `places.travel_estimate` (the travel work). At most five entries per answer, within one second. A failed, slow or missing estimate is left out and the week is told without it. Online entries never get travel.

**Limit:** the calendar helper sends no place or meeting link (`helper/Core/Handler.swift`: "no answer holds notes, attendees, places or addresses"). Until it sends a place, every entry is of unknown kind and no travel is worked out. Sending a place is a privacy decision for the owner.

## Voice

Overall picture, the busiest day, up to two highlights, one offer. About 50 words at most, at most three entries named. Times in words, no symbols. A follow-up answers for its day, the free times, or the next seven days. "Move that to Friday" is answered with a plain refusal: nothing on the calendar is changed.

## Chat

The same facts, with the whole week grouped by day as a markdown block: entries, clashes marked, free times, and any travel.

## Not in this version

- Reminders and tasks that are due are not read (`due` is empty).
- The helper sends no recurrence flag, so a routine is recognised by its repetition.
- The follow-up memory lasts 15 minutes and is kept in the voice session (or in the process when there is none). Nothing is written to memory or history.
- Changing an event is not possible from here.
