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

## What leaves a step

| Kind | Written by |
|---|---|
| `heard`, `route`, `gate`, `first_sentence`, `first_audio` | the voice turn |
| `pause`, `written`, `wait`, `interruption` | what only the machine with the microphone knows, told by the voice client after the reply (`app/local/turns/heard.py`). `wait` is from the person's last word to the first sound handed to the speaker. The client sends durations and a count, never a time of day or a word |
| `step` | each step of a tool's graph (`app/local/tool_graphs/shape.py`) |
| `tool_call` | the tool runtime, for every tool |
| `connector` | a tool server, a service or a hosted server |
| `model_call` | every call of a model that writes, with its tokens. All use, embeddings too, is in the ledger: `docs/usage.md` |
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
