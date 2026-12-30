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

## Which questions are the person's week

A question is taken only when the sentence is about the person's own week: "I" (or "we") busy or free in a week, or "my" or "our" week, schedule, calendar, agenda, plans or diary as its subject. The rule is whole-sentence patterns in `route.reading()`, not a week word found anywhere. "What's the weather like this week?", "Is the library full next week?" and "How's my mom doing this week?" are not taken. "What's on my calendar this week?" is taken (my calendar is the subject), so it gets the week answer rather than the old list card.

## Follow-ups and memory

A follow-up ("what about Thursday?", "and the week after?", "when am I free?", "move that to Friday") goes on only from the last week answer of the same conversation, and for five minutes. The memory is kept per tenant and conversation: `ask:<thread>` in chat (passed from the Ask graph) and the voice session in voice. Any other question clears it. Moving or cancelling is a follow-up only when an event, meeting or appointment is named, or "that" or "it" goes to a day; a reminder, timer, alarm, list, note, task, routine, song or music is never a change. A bare "today" is not a follow-up: it needs "what about", "on", "and" or "how about".

## Sources

- **Calendar:** the calendars that this Mac holds, read once through the calendar helper (`apple.calendar_events`). The helper expands repeating events and leaves out cancelled and declined ones. The week does not read the engine's Google Calendar connector: that connector imports events into the engine (`app/local/routers/calendar.py`), and `chief_of_staff/sources.py` reads only the helper. So there is no second calendar to merge. Within the helper's read, an entry in two calendars with the same title and times counts once.
- **Reminders due:** VoxScribe's own reminders (`ReminderStore`, pending, with a time in the span) and the open Apple Reminders that have a due date in the span (`apple.reminders`, one read). A read that fails is named in `sources_missing` as `reminders`; nothing is guessed.

## Facts (overview.build)

- Booked hours count time once where entries overlap. All-day entries are listed but add no hours. Arithmetic is done in UTC.
- Load: light, moderate or busy, from booked hours scaled to seven days (under 6 light, 20 or more busy).
- Busiest and lightest day: most and least booked hours in the span; ties go to the earlier day.
- Clashes: overlapping entries, and two in-person entries in a row where the trip from the first place to the second is longer than the gap (see Travel).
- Free blocks: at least 90 minutes inside 09:00 to 17:00 on each day.
- Highlights: up to three, clashes first, then entries at a place, then one-off entries in time order, and routine entries last. A title at the same time of day on two or more days is a routine, or the calendar says it repeats.
- Flags: `recurring` and `tentative` come from the calendar when the helper sends them, else `recurring` is found from the repetition only.
- Status: `ok`, `empty`, `partial` (the helper sent a truncated list) or `unavailable` (the calendar could not be read; nothing is said to be free).

## Clues from the helper (optional)

The helper adds four optional fields to each entry: `place` (only a plain place, never a link or a phone number), `online` (a meeting link is in the location, url or notes; the link is never sent), `recurring` and `tentative`. The engine reads them when they are there. An older helper sends none, and the week works as before: no place, so no travel. The helper's own steps to build and install are in `helper/README.md`; they need the owner at the Mac mini, because a rebuilt helper must be allowed to read the calendar again.

## Travel

Trips are asked through `places.travel_estimate`, in the background, and nothing waits for them before an answer is spoken.

- **From home** to each in-person entry with a place, for its leave-by time (at most five entries).
- **Between neighbours:** the trip from the first entry's place to the second's, for two in-person entries in a row that start within three hours of each other (at most two pairs). A trip longer than the gap is a travel clash.
- A finished trip is kept for 15 minutes under a hash of its places, so a later answer can use it. A failed, slow (over 20 seconds) or not-ok trip is left out.
- **Chat** waits up to 8 seconds for the trips it asked for, then shows the week with the trips that are back.
- **Voice** says a trip only when it is already known. In the first answer it is usually not, so the spoken week says nothing about travel; the next answer in the 15 minutes can.
- Online entries never get a trip from home.

## Voice

The overall picture, the busiest day, one clause for the reminders due (when there are any), up to two highlights, and one offer. About 50 words at most, at most three entries named. Times in words, no symbols; long titles are cut to six words without any mark.

The offer is about the day of the first clash when there is one, else the busiest day. Entries are called "things", because the helper does not say who else is in a meeting. A follow-up answers for its day, the free times, or the next seven days. "Move that to Friday" is answered with a plain refusal: nothing on the calendar is changed.

## Chat

The same facts, with the whole week grouped by day as a markdown block: entries, clashes marked, tentative entries marked, free times, any trips, and the reminders due. A reminder read that failed is said in the chat.

## Tests

`tests/week/test_week.py` has five cases with invented entries: the title cut, the offer day and the word "things", the two-trip limit, the travel clash, and the helper clues with and without them. They run in GitHub Actions. The owner's check script (the 20 scored checks and the must-pass checks) was run on the Mac mini with invented data, in a copy of the code, not against the live engine.

## Not in this version

- A helper that has not been rebuilt sends no clues: no place, no travel, no flags.
- No private flag: EventKit does not expose one.
- Attendees are not read, so a meeting is never told as a meeting.
- The follow-up memory lasts five minutes, per conversation, and is kept in the process only. Nothing is written to memory or history. A voice turn that the week rule does not see (another tool answered it first) does not clear it, so it can still be followed up within the five minutes.
- Changing an event is not possible from here.
- Google Calendar, through the engine's connector, is not read by the week (see Sources).
