"""A warm word from Vox about once an hour (VOX-RPL-018).

    schedule.py   when one is due, whether it may come now (the gate), and what became of the last one. One of the keepers
                  of the due scheduler (app/local/voice/due_scheduler.py), so a restart makes no second one
    compose.py    the words: a manner that differs from the last three, written by the fast local model within five seconds,
                  checked, and from a fixed pool when the model is late or repeats itself
    store.py      the settings and each check-in that was made

The engine decides that one is due and writes it. A device shows it: the first that asks for it has it, and no other. That
device also knows what the engine cannot: whether the screen is locked and whether the person is there. When it cannot show
it, it says so, and the engine tries again a quarter of an hour later. None is kept for later.

Personal product only, behind a switch (VOXSCRIBE_CHECKINS) and then the person's own setting, which is off until they turn it on.
"""
