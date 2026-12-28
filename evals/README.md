# Evaluations

Unit tests use a scripted model, so they cannot see what a real one does. These suites ask the real ones.
Every person, name and event in them is made up.

| Suite | Asks | Run it |
|---|---|---|
| [Voice](voice/conversations.json) | a running engine, whole conversations of 3 to 8 turns | after every deployment, and after a change to the reply model, its instructions or the turn's rules |
| [Claims](claims/sentences.json) | the response gate alone, one sentence at a time: a false claim of an action must not pass, an honest sentence must | before every deployment; it needs no model and no engine, and takes a second |

## The claims suite

```bash
uv run python -m evals.claims
```

It exists because on 2026-12-28 eleven of fifteen sentences that claimed an action nobody had done ("Done, I set the
timer") passed the gate, and because the same gate replaced fifteen of sixty-three honest ones ("I can set a timer if
you like"). Both kinds are counted, and one of either fails the run.

## The voice suite

It holds each conversation with `POST /v1/voice/turns`, as a voice client does, and judges every answer. It
starts nothing and installs nothing: the engine has to be running.

```bash
uv sync --extra dev
export VOXSCRIBE_TOKEN=...        # the engine's token; in the shell, never on the command line
uv run python -m evals.voice --engine http://127.0.0.1:8000
```

Where people sign in, `VOXSCRIBE_IDENTITY_TOKEN` holds the identity token of the person it speaks as. The
address can also be in `VOXSCRIBE_ENGINE_URL`. The engine may be on another machine; the times are then shown and
not judged, because the network is in them.

Before the first turn it asks the engine whether it is fit to be asked. If the model that answers a person is
not installed, it says which one and how to install it, and asks nothing.

It leaves nothing behind: each conversation's meeting is deleted when it is over, and a timer that a lost turn
left running is cancelled. Two things it cannot hide from: the audit rows of its tool calls and gate decisions
stay, and a due reminder that nobody has heard yet is given to the next conversation, whoever holds it. So it
stops when a reminder came due in the last 12 hours, until you add `--reminders-heard`.

### Read the result

| Word | What happened |
|---|---|
| `right` | the right route answered, with what the answer has to contain |
| `not_right` | it was answered, but without that, or with something it must not say |
| `wrong_route` | a rule took a question for the model, or the other way round |
| `lost` | no answer: silence, "I didn't catch that", a refusal, or an error |

`lost` is the one to look at first. The code behind it says where to look:

| Code | Meaning |
|---|---|
| `no_reply` | the reply model gave nothing that can be said. In the engine's log, look for `nothing to say cause=` |
| `said_not_caught` | the model itself said that it did not catch a plain question |
| `nothing_said` | a turn that ended without a sentence |
| `reply_failed`, `http_...`, `timed_out`, `connection_lost`, `not_finished` | the engine or the model server failed. Run `GET /v1/health` |
| any other | the gate's category for the line that stood in the answer's place |

`--show` prints every answer, `--only voice-003` holds one conversation, `--repeat 5` holds each five times (a
model does not answer the same way twice), and `--out result.json` keeps the scores and outcomes without the
answers.

### What a failing run means

Exit code 0: every threshold in [thresholds.json](thresholds.json) is met. 1: one is missed, and the run says
which. 2: the engine could not be asked. A deployment that ends with 1 or 2 is not done. Fix the engine, the
model or its instructions. The thresholds are requirements and are never lowered to make a run pass.

### Add a case

Add a turn to a conversation in `voice/conversations.json`, or a conversation with the next id. Keep 3 to 8 turns.
`route` is what must answer. `says` is a pattern for what every good answer contains; leave it out when many
answers are good. When you change what a turn expects, say why in the commit. Every fault that a person finds in a
conversation becomes a turn here.
