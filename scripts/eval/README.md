# The two 20-minute gates

One for the voice, one for the desktop chat. They share no run, no result and no streak.

    python3 scripts/eval/status.py            where both stand. Every report begins with this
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

**Every run that was begun counts**, also one that somebody broke by accident. `status.py` checks the evidence again each time and does not trust a `result.json` that
does not fit it.

When a streak is complete, the best, the worst and the funniest moment of it are saved as clips, in the results folder.

Results, recordings and settings are outside this repository (`~/.voxscribe/eval.json`, see `common.py`): they are private. So GitHub cannot check the gate, and a
pull request can only carry what the status printed.

What no program sees is listed in each `result.json` under `not_checked_by_program`.

## A real cut of the network

`python3 scripts/eval/wifi_off.py chat|voice --when before|waiting|answering` says how it switches the client's Wi-Fi off for ten seconds while you ask one question, and with `--yes` it
does so. The Wi-Fi comes back by itself, also when the script has died. Passed: one run at the engine, answered within 15 s of the cut, and nobody pressed anything. It is no run of a gate.
