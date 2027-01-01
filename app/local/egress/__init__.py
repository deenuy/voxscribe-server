"""The one gate through which something leaves this machine, and the book of what left (migration 084).

    gate.client(kind, ...)          an httpx client. Each request of it to another machine has its row before it is sent
    gate.going_out(kind, ...)       the same for a way out that is no such client: a service beside the engine that asks the internet for us
                                    (the web search, the page reader), a tool server in a process of its own (the weather), a library
    gate.use(app)                   switched on, by the engine and by the worker when they start. Without it nothing is written down

The row has the time, where it goes, the exact text that is sent and what caused it (app/local/cause.py), and afterwards how it ended. When
the row cannot be written, the call is not made: NotRecorded, which every caller takes for a service that cannot be reached, and the person is told so
in one sentence (gate.LINE), by voice and in the chat. What may go is
decided elsewhere (ask/outward.py, tools/network.py), before anybody comes here; nothing here changes it.

Keys never come into it: no header is written down, a parameter that is named like a key is left out, and so is every key that a caller names.
A new way out past this gate fails tests/egress/test_every_way_out.py.
"""
