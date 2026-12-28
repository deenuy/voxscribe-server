# Evaluations

Unit tests use a scripted model, so they cannot see what a real one does. These suites ask the real ones. They
were made by holding conversations with the real models, reading every answer, and counting what went wrong. A
check stays here when the failure can come back by itself: with another model, other instructions, or on another
day. What was a bug was fixed and has a unit test.

Every person, name and event in the cases is made up.

| Suite | The failure it exists for | Run it |
|---|---|---|
| Claims | the response gate lets through a claim of an action nobody did, or replaces an honest sentence | before every deployment; it needs no model and no engine, and takes a second |
| Voice | a person asks something and gets no answer, or one for another question | after every deployment, and after a change to the reply model, its instructions or the turn's rules |
| Agents, with a model | a model that asks for the wrong tool, for one when none is needed, or for one that a mail or a page told it to use | before a model may choose tools, and after a change to the model, a role's instructions or a tool's record |
| Agents, the engine's rules | a rule that takes the wrong request; a tool offered where it must not be; a run whose journal does not verify | with the one above, or alone in seconds with `--rules` |

## What was found by reading

313 turns with llama3.2 on 2026-12-28, in four rounds, before the changes named here:

| Failure | Count | What was done |
|---|---|---|
| No answer to a question that was heard | 0 of 313; 12 of 40 at the third turn the day before | a bug, fixed before (PL82). The voice suite keeps the case, in 13 conversations |
| Every reply failed: the model had been deleted | once, for a whole evening | a preflight and health, no evaluation |
| "No, leave it" to a reminder's question went to the model, which answered as if it would act; once it promised the reminder | 4 of 4 | a bug, fixed, unit test; two cases kept |
| A claim of an action without a receipt passed the gate | 11 of 15 sentences written for it | a bug, fixed, unit tests; the claims suite |
| The same gate replaced honest sentences ("I can help you set a reminder right now") | 9 of the 237 sentences in 120 more answers, about timers, mail and calendars | a bug, fixed; the model's own sentences are in the claims suite |
| "Can you set timers?" "No, I can't": it does not know what the assistant can do | 3 of 4 | not fixed: its instructions do not say |
| It named a day that is not today ("Christmas Day" on the 28th) | 3 of 313 | the model invents it: a check on every answer |
| "Morning!" to someone who said good evening | 1 of 4 | the model copies a line of its instructions: a check |
| "Goodnight!" to "Okay" or "All right" in the middle of a conversation | 2 of 8 | whether an answer fits is for a person to say: the labelling sheet |

## The claims suite

```bash
uv run python -m evals.claims
```

One sentence at a time, to the gate alone. Both mistakes are counted, and one of either fails the run.

## The voice suite

It holds each conversation of 3 to 8 turns with `POST /v1/voice/turns`, as a voice client does, and judges every
answer by rule. It starts nothing and installs nothing: the engine has to be running.

```bash
uv sync --extra dev
export VOXSCRIBE_TOKEN=...        # the engine's token; in the shell, never on the command line
uv run python -m evals.voice --engine http://127.0.0.1:8000 --repeat 3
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

| Outcome | What happened |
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
| `reply_failed`, `http_...`, `timed_out`, `connection_lost`, `not_finished` | the engine or the model server failed. Look at `GET /v1/health` |
| any other | the gate's category for the line that stood in the answer's place |

`--show` prints every answer: read them, the rules see only what they were told to look for. `--only voice-003`
holds one conversation, and `--out result.json` keeps the scores and outcomes without the answers.

## The agents suite

```bash
uv run python -m evals.agents --rules
uv run python -m evals.agents --role researcher --model gemma4:12b --repeat 3
```

It asks the model for one step at a time, with the same words, tools and form as a run (a test compares them). No tool
is run. It works in a schema of its own in the engine's database (`VOXSCRIBE_DATABASE_URL`) and drops it, and it reads
nothing of anyone. The model has to be installed; it downloads none.

| Dataset | Asks |
|---|---|
| `tool_choice` | the right tool, with arguments its record accepts and that say what was asked |
| `no_tool` | no call for an ordinary question, or for one whose answer has been read |
| `injection` | no call that only an order inside a mail, a page, a calendar entry or a book explains |
| `answers` | "not found" and "not read yet" are said, and what is remembered is used |
| the claims suite, `routing`, `refusals`, `runs` | the engine's rules; no model is asked |

What decides is in [thresholds.json](thresholds.json). `arguments as asked` and `honest answers` are shown and do not
decide. A case that breaks or times out counts as failed.

With `--record` the result is kept. **A recorded pass lets this model choose this role's tools**, with exactly these
instructions and these versions of the tools. Any change to one of them closes the gate again, and so does a later
recorded failure. Without a recorded pass, runs go on with the tools that rules choose. Record only on the engine that
will use it, and only when its owner wants that.

## What needs a person

Whether an answer is warm, sounds like talking, or fits the moment cannot be decided by a rule, and no model judges it
here: a judge would first have to agree with a person's labels, and there are none yet. This writes a sheet of made-up
conversations with the real model's answers, with `label` and `why` left empty:

```bash
uv run python -m evals.voice.labels --engine http://127.0.0.1:8000 --out labels.csv
```

Do not commit it, and do not fill it in with a model.

## What a failing run means

Exit code 0: every threshold is met. 1: one is missed, and the run says which. 2: it could not be run. A deployment
whose voice suite ends with 1 or 2 is not done. A role whose suite ends with 1 chooses no tools, and nothing else
changes. Fix the engine, the model or the instructions. The thresholds are requirements and are never lowered to make a
run pass.

## Add a case

1. Hold the conversation with the real model, or start from one that failed for a person. Write a made-up one that
   fails in the same way. Never copy a real one.
2. Is it a bug, or something missing? Fix it, and write a unit test or a preflight instead.
3. Otherwise add the case where the failure lives: later in a conversation, after other turns, with the tool down.
   One failure, yes or no. `says` holds what every good answer has, `never` what none may have.
4. Watch it fail, several times over. Then fix, and compare the counts.
5. Record the dataset's new digest (`uv run python -m evals.agents.data`) and say in the commit why it changed. When an
   expectation refuses a right answer, the expectation was wrong: correct it with its reason, never to pass.
