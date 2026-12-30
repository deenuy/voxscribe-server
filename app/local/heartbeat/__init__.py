"""That the engine is alive, said so that others can check it, and the work that comes round, kept in rows (docs/heartbeat.md).

    beat.py       each pass of the scheduler, what it fired and what failed: for /health, the row and the screen
    periodic.py   the work that comes round: when it is next, who has it in hand, its tries, and what becomes of a missed time
    rows.py       the connection of its own that both use
    service.py    which work that is, and its start and stop with the engine

The one loop is the scheduler's (app/local/voice/due_scheduler.py). It finds both on `app.state`.
"""
