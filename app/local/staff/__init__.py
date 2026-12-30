"""The AI staff: who works for the person, and every piece of work that somebody owns (docs/staff-board.md).

    states.py       what a piece of work is, its states, and which change is allowed. Pure
    source.py       what the board asks of whoever keeps work of its own, and how they say that they do
    store.py        the few rows of its own (migration 080): what has no home elsewhere, each change with its event
    person.py       what the person set: routines, watches, the brief, the calendar, check-ins
    handed.py       what was handed over: long work and background runs, with the approvals they wait for
    upkeep.py       the engine's own work: memory, feeds, tidying, the backup
    board.py        all of it as one picture, and the actions on it
    chief.py        Vox as the chief of the staff: the look that closes what is over and notices what is late
    say.py          "what is my team working on?", told from the board and by no model

The tables of each feature stay the truth. The board reads them; it keeps no copy.
"""
