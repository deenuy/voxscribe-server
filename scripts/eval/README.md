# The two 20-minute gates

One for the voice, one for the desktop chat. They share no run, no result and no streak.

    python3 scripts/eval/status.py            where both stand, one line each. Every report begins with this
    python3 scripts/eval/status.py --full     every run, with its reason
    python3 scripts/eval/voice_20min/runner.py --help
    python3 scripts/eval/chat_20min/runner.py --help

**A run passes** when its evidence shows all of this, and `verify.py` alone decides it:

| | Voice | Chat |
|---|---|---|
| Length | `audio.wav` is 1200 s or longer by ffprobe, and the last sound comes at 20:00 or later | 20:00 or more from the first message to the last answer |
| Amount | | 60 messages or more |
| Breaks | none before 20:00, whoever found it: the program, the rig, the one who tested, the judge | the same |
| Score | 80 or more, no dimension under 3, added up by the program from the judge's ten scores | the same |

**The judge** is a model of its own, in a process of its own, without the project, its instructions or the report of whoever ran the test. Its raw output is kept
beside `result.json`, and it is asked once for each run.

**A streak** is three passes in a row on one version: the same commit of the engine, and of the voice client or the app. Every new commit on main sets it to 0.

**Every run that was begun is listed**, also one that somebody broke by accident. Ten are allowed for each mode. Only the owner takes one out of that count: the run
gets an `excused.json` with their words and the date. It stays in the list with its result. `status.py` checks the evidence again each time and does not trust a `result.json` that
does not fit it.

**Network drops are marked [NET]** and kept apart from faults of Vox. `net.py` looks at the network every second of a run. When Vox's answer begins within 15 s of a drop, it is no break.
When it does not, the run has failed, and the report says that it was the network. Without a line in `net.jsonl` nothing is called a drop.

**A line that covers the silence excuses no slow answer.** When the voice is late, the client says "One moment." by itself. So the gate looks at two times: the first sound, which may not come later
than 8 s, and the first sound of the answer itself, which may not come later than 15 s. The second one is the client's own report to the engine, and `finish` keeps it for each turn in
`waits.json`. The speed is measured on it. Without that file the first sound counts for both, and the report says so.

**The voice needs one run more.** After 3 of 3 with the virtual microphone, `runner.py start <n> --room` plays the person's lines aloud from the Mac's loudspeaker into its real
microphone, while Vox answers through the same loudspeaker. Same rules, same judge, same commit. Until it passes, the voice is not done, and the status says so. It counts neither into the streak nor into the ten.

**Travel mode** (`"speed": "travel"` in the settings): while the owner is far from the server, the speed is measured and judged and decides nothing. Dimension 10 is then how turns are
taken, alone. The breaks stay: 8 s of silence by voice, 15 s without an answer in the chat. Such a result says `travel mode`, it makes no streak with full ones, and three of them are no
full pass: the speed gate runs again when the owner is back. In the full mode the lower one of the two halves of dimension 10 counts.

When a streak is complete, the best, the worst and the funniest moment of it are saved as clips, in the results folder.

Results, recordings and settings are outside this repository (`~/.voxscribe/eval.json`, see `common.py`): they are private. So GitHub cannot check the gate, and a
pull request can only carry what the status printed.

**The report of a run** is `run-<n>/run-report.md`, written by `report.py` at the end of each run and shown to the owner after the status. Numbers come from the evidence, grades and
quotes from the judge, the cause of a bug from whoever looked for it (`bugs.jsonl` and `notes.json`, see `report.py`). `transcript-timed.md` has the time of day of every turn, and the
summary of all runs of both modes is one file in the results. After a repair: write the bug's state, and run `report.py` again.

What no program sees is listed in each `result.json` under `not_checked_by_program`.

## A real cut of the network

`python3 scripts/eval/wifi_off.py chat|voice --when before|waiting|answering` says how it switches the client's Wi-Fi off for ten seconds while you ask one question, and with `--yes` it
does so. The Wi-Fi comes back by itself, also when the script has died. Passed: one run at the engine, answered within 15 s of the cut, and nobody pressed anything. It is no run of a gate.
