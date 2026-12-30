"""What runs a specialist: an agent with one job, a memory of its own and a process of its own (VOX-AGT, docs/career-scout.md).

    spec.py       what a specialist is: a file, and no copy of the engine
    tasks.py      a piece of work that is handed over, what is said of it on the way, and what comes back. The rows and their leases
    presence.py   whether a person is talking or waits for an answer, told from the engine to the worker
    gate.py       a model is asked only while nobody talks, one call at a time, and a call under way makes way
    tools.py      the tools that a specialist may use, and no other
    worker.py     takes work, keeps its lease, tries again, stops when it is told to
    states.py     how a piece of work stands, in the words of the staff board (app/local/staff/states.py)
    board.py      its work on that board

This package knows no agent. Who there is, is said by the program that starts the worker (app/local/worker.py). The worker writes only the
rows of its work and of its agents: the engine alone tells a person anything (ask/routines/research.py once).
"""
