# Traces: what the assistant did

One tracer serves the whole platform. Every turn, every run of the agents and every scheduled job has one trace: a list of
steps with a name, a time and how it ended. **No trace holds a word of anybody**: only names, codes, counts, times and
identifiers that are on a list (`app/local/observability/spans.py`). A text put there by mistake is dropped.

```
turn  weather            812 ms   complete
  heard                    3 ms   ok
  step   understand        2 ms   ok
  step   do              190 ms   ok        no place of that name
    connector weather    181 ms   refused
    tool_call            188 ms   failed    no_such_place
  step   check             0 ms   ok
  step   do              540 ms   ok        tried another way
  step   say               0 ms   ok
  gate                     1 ms   pass
```

(Drawn as a tree here. The records are a flat list under the turn.)

## Read them

| Call | Gives |
|---|---|
| `GET /v1/traces?kind=turn&limit=50` | the newest turns, runs (`run`) or jobs (`job`) |
| `GET /v1/traces/{id}` | every step of one. The id is that of the turn or the run |
| `GET /v1/traces/status` | how much is kept, and how many were lost |
| `uv run python -m app.local.observability.latency` | the steps of recent turns (median, 95th, 99th) against their time budgets, how long the person waited, and how many interruptions there were |
| `uv run python -m app.local.observability.scorecard` | what a person notices of the voice, each figure with its count, and a real microphone apart from replays and synthetic voices |

## What leaves a step

| Kind | Written by |
|---|---|
| `heard`, `route`, `gate`, `first_sentence`, `first_audio` | the voice turn |
| `pause`, `written`, `wait`, `interruption` | what only the machine with the microphone knows, told by the voice client after the reply (`app/local/turns/heard.py`). `wait` is from the person's last word to the first sound handed to the speaker. The client sends durations and a count, never a time of day or a word |
| `network`, `voice`, `stop` | from the voice client too: the way to the engine and back without the engine's own time, from the first sentence's arrival to its first sound, and from the first sound of an interruption to the order to stop (the speaker plays up to 40 ms more, and its own delay). `sound` on these steps says where the sound came from: `microphone`, `replay` or `synthetic` (`VOXSCRIBE_SOUND_SOURCE`) |
| `draft` | what became of the words that were sent early: `taken`, `words_changed`, `needs_more`, `by_rule` or `withdrawn`, how many were begun (`tries`) and how long the lead was |
| `turn_hint` | what the audio model said of the turn's pauses, against what the person did: counts, and the time it would have saved |
| `step` | each step of a tool's graph (`app/local/tool_graphs/shape.py`) |
| `tool_call` | the tool runtime, for every tool |
| `connector` | a tool server, a service or a hosted server |
| `model_call` | every call of a model that writes, with its tokens, its first word and the time to read it into memory (`load_ms`). All use, embeddings too, is in the ledger: `docs/usage.md` |
| `memory` | a look into memory, for an answer or a role |
| `handoff`, `review`, `proposal`, `delivery` | a run of the agents |

## Add one

Anywhere in the engine, without passing anything along:

```python
from app.local.observability import trace as traces

began = traces.now_ms()
...
if (trace := traces.current()) is not None:
    trace.add("connector", name="my_server", since_ms=began, status="ok", connector="my_server")
```

Scheduled work gets a trace of its own with `async with traces.job(app, "my_job"):`. A new kind or attribute has to be put
on the list in `spans.py` first. Do not make another kind of record.

## Limits

- Kept for 30 days and 1024 MB for each person: `VOXSCRIBE_TRACE_RETENTION_DAYS`, `VOXSCRIBE_TRACE_MAX_MB`. Neither can be 0.
- A step waits in a queue of 2,000 and is written a moment later. A full queue drops it and counts it. No turn waits.
- Senior care and classroom keep no traces.
- Erase and export cover them.
- No outside viewer is set up. The app shows them under Agents > Monitoring.

## Langfuse

The same traces in a viewer that you run yourself. Off until `VOXSCRIBE_LANGFUSE=on` and both keys of its project are in the settings file:

| Setting | What |
|---|---|
| `VOXSCRIBE_LANGFUSE` | `on` or `off` |
| `VOXSCRIBE_LANGFUSE_PUBLIC_KEY`, `VOXSCRIBE_LANGFUSE_SECRET_KEY` | the two keys of the project, made in Langfuse |
| `VOXSCRIBE_LANGFUSE_URL` | `http://127.0.0.1:3100` unless it is set |

- **On this machine** (`127.0.0.1`, `localhost`) it gets the words too: what was asked and answered, the instructions and the conversation that a model was given, and the arguments
  and the result of a tool. **Anywhere else it gets none**, only what the engine's own traces hold. The address decides it in the code, and no setting can.
- Nothing waits for it. What cannot be sent while it is away is lost and counted.
- A conversation that is deleted, something that is forgotten, an erase, and a trace past `VOXSCRIBE_TRACE_RETENTION_DAYS` are deleted there too. When it does not answer, that waits
  in `langfuse_deletions` and is tried every five minutes.
- The engine's own traces, its log and its events still hold no word.
- Search answers of Google Maps are left out, as everywhere.
- Its own backups and who may sign in there are Langfuse's.
