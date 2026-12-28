# AI usage: what the assistant used its models for

Every call of an AI model leaves one row: which model, for what, how many tokens, how long, how it ended, and what it cost.
The models run on the owner's own machine today and cost no money. They cost time, and tomorrow another model may cost
money, so the counting is there before it is needed. **No row holds a word of anybody**: no prompt, no answer, no title.

## Read it

| Call | Gives |
|---|---|
| `GET /v1/usage?period=24h\|7d\|30d\|month` | the figures, against the period before: in all, by day, by feature, by model, by provider, and what failed |
| `GET /v1/usage/calls` | the newest calls, one by one, with a cursor (`feature` and `status` filter) |
| `GET` and `PUT /v1/usage/limits` | the person's own limits and how far each is used |
| `GET /v1/usage/export?rows=calls\|days` | the same as a CSV file |

The app shows it under Agents > AI usage. Days and months are cut in the time zone of the person's profile, else in the
machine's (`VOX_TIMEZONE`). A period is compared with one that is as long: today so far is not compared with a whole day.

## What is in a row

- `provider`, `model`, `kind` (`chat` or `embedding`) and `feature`, which the caller names.
- `tokens_in`, `tokens_out`, and `tokens_cached` where the provider says so. `estimated` is true when the model server gave no
  count: the tokens are then the length of the text, four characters to a token. That is so for the calls that go through
  voxscribe-core (summaries, titles, notes, tasks, Ask, the upkeep of memory) and for every embedding, and for a reply that
  was stopped before its end. An estimate is never shown as a count.
- `status`: `ok`, `failed` with an `error_code`, `stopped` (the engine gave it up, for example because the person began to speak)
  or `refused` (a limit held it back; no model was asked).
- `duration_ms`: from the request to the end of the answer. It holds the time that the model server let the call wait.
- `own_machine`, `cost_micros` in millionths of `currency`, and `rate_version`.
- `trace_id`, and `turn_id` or `run_id`: the same work in `docs/traces.md`. The trace's `model_call` step and the row are written
  from the same counts by the same code. An embedding has a row and no step: the trace says `memory` for it.

What is **not** counted: recognising speech and speaking. Both run inside the engine many times in a sentence, have no tokens
and no price, and are measured by the traces. An embedding of several texts is one row, although the server is asked once for each.

## How it works

`app/local/usage/meter.py` is the one place that measures. The reply model and the models of a run use its `Call`; every other
model is wrapped when the engine makes its providers, and a wrapped provider shows no other way to be asked. The row goes on
a queue of 2,000 and is written a moment later by the writer that the traces have (`app/local/observability/tracer.py`). A full
queue drops the row and counts it: `dropped` in `GET /v1/usage` and `usage` in `GET /v1/health`. No call waits for it.

A test (`tests/usage/test_rates_and_words.py`) fails when a model server is asked from any other file.

### How the newest reply was written

`GET /v1/runtime/activity` gives it, and `app/local/usage/answers.py` keeps it: in memory only, the newest of each person, gone with
the engine and with an erase. The meter fills it from the clock it uses for the row, so the first token here and the one in the trace
are the same number.

- `firstTokenMs` runs from the request to the first piece, by the engine's monotonic clock. Loading the model and waiting for its
  server are in it.
- `tokensPerSecond` is the model server's own count over the time it wrote (`eval_count` and `eval_duration` of Ollama). A reply that
  was stopped has none, and neither has a server that does not say: it is null then, never worked out from the text.
- `loadMs` is the server's too. From 1,000 ms `coldStart` is true.
- `samples` are at most 128 pairs of a time and the pieces that had come by then. A long answer keeps every second one, then every
  fourth. A reader that is held up finds several pieces at once; they are one sample, whose speed is the average over the wait.

`POST /v1/runtime/test` measures the same with a fixed question (`app/local/speed_test.py`): the instructions of a reply, temperature 0,
at most 96 tokens and 60 seconds. It waits up to 10 seconds for a quiet moment, stops when somebody begins to talk, writes no
conversation and is counted as `speed_test`. The result is what this machine did at that moment, with all else that ran on it.

### Add a feature

Put its name and its label in `app/local/usage/features.py`, then name it around the call:

```python
from app.local.usage.features import doing

with doing("summary"):
    summary = await asyncio.to_thread(summarize_meeting, llm, segments)
```

A caller that names none is counted as `other`.

### Add a provider

Give the object a `name` of the form `provider:model`, a `url`, and `stream(system, prompt, max_tokens)` or `embed(texts)`, and return
it from `select_providers()` (`app/local/providers.py`). It is metered from then on. A provider that names no `url` is taken to be
outside the owner's machine.

A model is the owner's own when its server is this machine or in a private network, and its name does not end in `cloud`. A server
of your own that passes calls on to a paid one looks like your own to the engine: give it a public name instead.

### Add a rate

The engine ships no price for a paid model, because a price from memory would be wrong. Without one the cost is unknown (`null`),
never 0. Name a file in `VOXSCRIBE_USAGE_RATES_FILE` and start the engine again:

```json
{
  "version": "2027-01-31",
  "currency": "USD",
  "rates": [
    {"provider": "acme", "model": "big", "from": "2027-01-01", "in": 1.5, "out": 6, "cached": 0.2}
  ]
}
```

A rate is for a million tokens and holds from the start of its day in UTC. Add another entry when a price changes, with a later `from`
and a new `version`: earlier rows keep what they cost. `cached` is optional; without it cached tokens cost the full price.
One file has one currency. A cost is rounded up to a millionth. A file with a mistake stops the start and says where.

## Limits

None is set by default. A limit is for all use or for one feature, for a day or a month, in tokens or in money.

- It counts all use, the owner's own models too. Those cost no money, so only tokens of theirs count.
- From 80 percent its `state` is `near`, and from 100 percent `over`. The app says both.
- With `"onReach": "stop"`, a model **outside** the owner's machine is not asked any more. A spoken question gets a sentence that says
  so, and a request gets `limit_reached`. The owner's own models are never refused: for them a limit only warns.
- A money limit cannot count a call without a known price. `unpricedCalls` says how many there are.
- Calls that run at the same moment can go over a limit together. After a change of the currency, set money limits again.
- When the database cannot be asked, the last answer holds.

## What is kept, and for how long

- Single calls for 90 days (`VOXSCRIBE_USAGE_RETENTION_DAYS`, at least 62), then the sums of their days for three years
  (`VOXSCRIBE_USAGE_SUMS_RETENTION_DAYS`). `rows=days` in the export has both.
- Each person has their own rows, in their own schema. Erase removes them, and a call that is still under way leaves none.
  The copy of everything (`GET /v1/data/export`) has them.
- Senior care and classroom keep none, as they keep no traces, and take no limit.
