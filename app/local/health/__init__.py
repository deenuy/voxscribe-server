"""How a computer and its network do, also while nobody talks (system_health, migration 086, docs/record.md). So a drop is known and not guessed.

    look.py      what this computer says of itself: load, memory, the kind of link, its signal, whether the router and the internet answer
    diary.py     a file on this computer that gets each line first, because the database may be what cannot be reached
    watch.py     looks every few seconds: a line for each change at once, and one a minute
    store.py     the lines in the database, and how long they are kept

The engine's computer and the client's run the same code. Nothing here knows a word of anybody. No name of a network, no address and no name of
a device is kept: a short digest of it, with a salt that never leaves the computer, so that a change shows and nothing else does.
"""
