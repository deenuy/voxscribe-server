"""Moods: how Vox speaks follows the person's day (VOX-PSN-009).

    profiles.py   what a mood is: a short persona, words to sound like and to avoid, six dials, example lines, how the voice
                  and the robot move, and how check-ins behave. Nine come with the engine. `block()` makes the few lines a
                  model is given
    schedule.py   the two timetables (weekdays, weekends) and which mood an hour has
    resolve.py    which mood holds now, by code and with no model: distress, then the person's own choice, then a serious
                  task, then the timetable. Also the words by which the person changes it ("work mode", "back to auto")
    store.py      the settings, the changed profiles, and each change the person made
    service.py    what the rest of the engine asks: the lines for a prompt, the note for this turn, the mood of a check-in

A mood changes how something is said. It never changes what is true, what is looked up or checked, or what Vox may do:
its lines come after the engine's own instructions, and no tool, gate or approval reads them.

Personal product only, behind a switch (VOXSCRIBE_MOODS). The timetable is off until the person turns it on.
"""
