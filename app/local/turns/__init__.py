"""What one turn does once the words are known, for the engine's own microphone and for a voice
client elsewhere.

    router.py            which route answers the words: rules first, then the reply model
    local_tools.py       questions one fast tool answers in the turn; add a route here
    background.py        the one place a turn hands work to the background
    text_reply.py        a reply decided by the gate sentence by sentence, for a client that speaks
                         it itself
    client_sessions.py   a client's session across turns, and one turn of it
    due.py               a reminder or timer that comes due for a client
    untrusted.py         the boundary around text the engine did not write

The voice host (app/local/voice/host.py) reaches router.py through its delegate adapter. The route
(app/local/routers/voice_turns.py) reaches it through client_sessions.py.
"""
