# Trace viewer (Langfuse)

`langfuse` in `GET /v1/tools`, group Developer. No conversation and no agent uses it. It is for the person who
wants to see what the assistant did.

## What it does

The engine keeps a record of each voice turn and each background run: which rule or model took it, every tool
call, every gate decision, and how long each step took. When a Langfuse 4 runs on the same machine and its key is
stored, the engine gives it those records, and they can be looked through as a tree with times.

Without Langfuse nothing changes: the records are kept in the engine's own database either way, and no turn, run
or evaluation needs the viewer.

## How it works

```
 a voice turn, a run           app/local/observability/turns.py, app/local/agents/port.py
        |  names, counts, codes, times, identifiers
        v
 the allow list                spans.py: what is not named there is dropped
        v
 a queue in memory             tracer.py: 2000 spans; full: the newest is dropped and counted
        v
 table trace_records           store.py: 30 days and 1 GiB for each person, the oldest go first
        |  every 30 seconds, when the viewer answers and no reply is being made
        v
 Langfuse on this machine      sending.py, langfuse.py: POST /api/public/otel/v1/traces
```

The engine never starts, stops or configures Langfuse, and never waits for it. It looks every half minute.
Records wait while it is stopped, and go when it runs.

Each record is sent once. Langfuse 4 may show a span twice when it is sent twice, so a record is marked before
it is sent and again when Langfuse has said yes. When an answer is lost, the engine asks Langfuse which records it has
(`GET /api/public/v2/observations`) before it sends any of them again.

A trace is found by its turn or its run: the trace's id is the turn's or the run's identifier without the dashes.

## Files

| File | What is in it |
|---|---|
| `app/local/observability/spans.py` | what a record may hold |
| `app/local/observability/tracer.py` | the queue and its writer |
| `app/local/observability/turns.py` | the trace of a voice turn |
| `app/local/observability/store.py` | the table: writing, bounds, marks |
| `app/local/observability/sending.py` | when and what is sent, erase and age at the viewer |
| `app/local/observability/langfuse.py` | the only file that knows Langfuse's API. Another viewer replaces this one |
| `app/local/observability/latency.py` | the steps of recent turns against their budgets |
| `app/local/routers/traces.py` | `GET /v1/traces/status` |

## Inputs, outputs and limits

A record holds: identifiers (session, turn, run, tool call, proposal), names (tool, agent, model, route), codes
(status, error, gate category), counts (words, characters, tokens, calls) and durations. It never holds what a person
said, a prompt, an answer, an argument, a result, a title, an address or a key, and no setting changes that.

| Limit | Value |
|---|---|
| Spans waiting in memory | 2000, then the newest is dropped |
| Records in one request | 100 |
| Look at the viewer | every 30 seconds |
| Time for a request | 15 seconds; an erase waits at most 10 |

Senior care and classroom keep no traces.

## Permissions and what leaves the machine

Nothing leaves the machine. The address of the viewer has to be a loopback address over http; with any other the
engine does not start and names the setting.

Use a Langfuse project that belongs to VoxScribe alone, with a key of its own. A key reaches one project, so the
engine cannot see or change what another program keeps in the same Langfuse.

## Settings and secrets

| Setting | Default | Meaning |
|---|---|---|
| `VOXSCRIBE_TRACE_VIEWER_URL` | `http://127.0.0.1:3000` | where Langfuse answers on this machine |
| `VOXSCRIBE_TRACE_RETENTION_DAYS` | 30 | 1 to 365 |
| `VOXSCRIBE_TRACE_MAX_MB` | 1024 | for each person; it cannot be switched off |

The key is a connector secret, never a variable. To set it up:

1. In Langfuse, make a project for VoxScribe, then a project API key (Settings, API keys). Copy the secret key and, beside
   it, the project's id. An older Langfuse shows a public key (`pk-lf-...`) in place of the id; use that.
2. In the app, open Tools, then Trace viewer. Account name: the project id (or public key). Password: the secret key
   (`sk-lf-...`).
3. Within half a minute the state is Ready. Off means that the key is stored and Langfuse is not running, which is
   normal.

## Run it alone

With no Langfuse and no engine, against the pretend one of the tests:

```bash
uv run --extra dev pytest tests/observability/test_viewer.py -q
```

The records of the last turns against the budgets of a voice turn, from the engine's own database:

```bash
VOXSCRIBE_DATABASE_URL=postgresql://localhost:5432/vox_try uv run python -m app.local.observability.latency
```

## Test it

`tests/observability/` covers the allow list, the queue, the bounds, sending once whatever breaks, erase, and that
the trace of a turn and of a run agrees with the engine's own rows. The pretend Langfuse in it was written from the
public documentation. To check a real one, open a trace after a conversation and compare the number of its steps with

```bash
psql postgresql://localhost:5432/vox_try -c "SELECT trace_id, count(*) FROM trace_records GROUP BY 1 ORDER BY max(started_at) DESC LIMIT 5"
```

## What goes wrong and how to tell

`GET /v1/traces/status`:

| What it says | What to do |
|---|---|
| `viewer: not_configured` | store the key |
| `viewer: stopped` | start Langfuse when you want to look. Nothing is lost inside the bounds |
| `reason: credential_refused` | the key is not one of this Langfuse. Replace it |
| `reason: key_lost` | the engine's own key in the keychain is gone. Enter the key again |
| `reason: keychain_unavailable` | log in on the engine's machine |
| `waiting` grows while `running` | look in the log for `traces: a batch was not taken outcome=...` |
| `removedUnsent` above 0 | records grew too old, or were too many, before the viewer ran |
| `dropped` above 0 | the queue was full, or the database did not take them. Health shows `traces: degraded` |
| `eraseOwed: true` | see below |

When a person's data is erased (`DELETE /v1/data`), their traces at the viewer are removed too. The header
`X-Trace-Viewer` of the answer says `removed`, `none`, or `owed` when Langfuse was stopped. The key goes with the
data, so an owed removal is carried out when a key is stored again and Langfuse runs. To do it by hand, delete the
VoxScribe project in Langfuse.

## Change or remove it

To let a trace carry something new, add it to `ATTRIBUTES` in `spans.py` with the kind of value it may have. Never a
text. To use another viewer, write a class with `answers`, `accepts`, `send`, `holds` and `remove`, and give it to
`Sender`.

To stop sending, delete the key in the app. To remove the viewer altogether, delete `langfuse.py`, `sending.py`, this
page, its line in the index and `langfuse` in `app/local/connector_secrets_catalog.py`; the engine's own records stay.
