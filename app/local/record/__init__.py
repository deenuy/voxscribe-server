"""The record of each conversation, written while it goes on (migration 086, VOXSCRIBE_CONVERSATION_RECORD).

    recorder(app)       what the engine calls: keeper.py. Each call puts one thing on a queue and returns. Nobody waits for it
    setup.py            which setup it was: versions, models, persona, a digest of the settings
    recover(app)        at a start: what the last one left open is closed as what it was, and never as a normal end
    close_quiet(app)    a typed conversation has no end of its own: after half an hour without a word it is over

What was said is not in it: a turn has its words in turns or ask_runs before anybody answers. This adds what those do not hold, and no word.
"""
from app.local.record.keeper import close_quiet, recorder, recover, start, stop

__all__ = ["close_quiet", "recover", "recorder", "start", "stop"]
