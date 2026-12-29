"""The voice client: the voice host on the machine the person is at, the engine on another one.

A small process of its own (`voxscribe-voice-client`), started and watched by the desktop app. It
runs the engine's own voice host (app/local/voice/host.py) with ports that need no database: the
microphone, the wake phrase, the recognizer, turn-taking, interruption and the Caramel voice are
here; every reply comes from the engine (VOX-WAK-013, VOX-RPL-013, IDS-DSK-012).

  link.py     the engine's address, its token, whether it answers, a turn's reply, its events
  ports.py    the host's ports for a client: replies, gate, session ledger, one voice
  host.py     the host with the engine's word final: what it says, and when a session ends
  client.py   the client's state, the app's commands, start and stop
  main.py     the process: environment in, one JSON object a line on stdin and stdout

  alone.py    the time and sums while the engine is away, when that is turned on

What leaves this machine is the text of a turn a person said to the assistant, and with
VOXSCRIBE_HEAD_START=on also the words so far in its last pause, so that the answer can be got ready. After a reply, how many clauses of it were
played and how long the person waited. Audio never does.
"""
