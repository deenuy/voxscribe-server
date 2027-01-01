# The sound of the voice gate

The person's lines are played into a virtual sound card that the app uses as its microphone, and what Vox says is taken from its own process. Left in
`audio.wav` is what Vox hears, right is what it says, on one clock.

Needed on the client: BlackHole 2ch, SwitchAudioSource, ffmpeg. Nothing is installed by these files. `$VOX_EVAL_WORK` is a folder outside the
repository for what is made on the way.

| File | What it does |
|---|---|
| `tap.swift` | `tap <pid of the voice client> $VOX_EVAL_WORK/tap.raw`: records what that one process plays. Begin it 10 to 20 s after the client started. It needs the new pid after each restart |
| `room.py` | a faint noise, so that the silent line is no dead microphone. Runs as long as the test |
| `calls.swift` | prints which programs record. A call ends the test, and the sound is given back: the person who owns the computer comes first |
| `vol.swift` | reads and sets the volume of a device |
| `wins.swift` | the number of the app's largest window, for the pictures |
| `rig.py`, `talk.py` | play, record and measure; `../runner.py` starts and stops them |

`$VOX_EVAL_WORK/restore.sh` is yours to write: it puts input, output and volume back as they were. `runner.py start` refuses to begin without it.

`BUSY` in that folder says which run is going on, of either mode, and no other begins. A file `PAUSED` there, which the watch for calls writes, keeps every run from beginning.
