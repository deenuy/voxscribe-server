# Weather

## What it does

Gives the weather for a named town or city: now and today, tomorrow, or the coming week. Personal and
IdeaScribe only. It is off until the operator chooses a provider.

## How it works

The tool server asks the provider for the place, then for the forecast, and writes one or two sentences from
the numbers. Text from the provider is not passed on, apart from the place's name cut down to letters. When
there is no answer there is no forecast: the scripted line says so.

There is one provider, Open-Meteo. It needs no key and covers the world. Its [terms](https://open-meteo.com/en/terms)
allow non-commercial use within daily, hourly and per-minute limits, and its data is under CC BY 4.0, so show
`source` beside a forecast. A product with subscriptions or advertisements needs its paid plan or another
provider.

In a conversation the answer comes in the same turn, from the tool's graph, with no model:

```
understand ──> do ──> check ──> say
    │           ^       │
    │           └───────┘   "London Ontario" once more as London in Ontario
    └──> ask                "For which town or city?", asked once
```

- Without a place it takes the town set for the morning brief, then a remembered "I live in ...". With neither it asks.
- With a region ("London, Ontario") only a place in that region counts. It never answers for another London.
- "Will it rain", "do I need an umbrella": yes from 60 percent, "it might" from 30, "probably not" below.
- A named day or the weekend is said alone. The past is not answered here.

Asking takes about 0.7 seconds, and the first time after five quiet minutes a little longer: the tool server has to
start. There are outside weather servers for MCP. They are not used: this one has the same source, asks for less, and
its definition is checked before each use.

## Files

- `app/local/tool_graphs/weather.py`: the words it knows and the steps; the shape is `tool_graphs/shape.py`
- `app/local/tools/weather.py`: the provider interface, Open-Meteo, and the sentences
- `app/local/connectors/servers/weather_server.py`: the tool server
- `app/local/tools/builtin.py`: the record `weather.forecast`
- `app/local/connectors/catalog.py`: the connector `weather`

## Inputs, outputs and limits

- In: `place`, at most 100 characters; `period`: `today`, `tomorrow` or `week`.
- Out: `summary`, at most 1000 characters; `source`; `result_count`, the number of days. Degrees are Celsius.
- Time limit: 12 s, with 4 s for each request. An answer from the provider over 256 KiB is refused.

## Permissions and what leaves the machine

It is a remote tool: refused in senior care and classroom, refused when the profile turns the network off, and
refused unless the person's privacy setting is "connectors". A refused call sends nothing.

What leaves: the place that was asked about, its coordinates rounded to one decimal degree, and the number of
days. No account, key or cookie, and nothing about the person. The provider sees the network address of the
request and says it keeps its server logs for 90 days. The audit row keeps the period, and a digest and a length
of the place.

## Settings and secrets

- `VOXSCRIBE_WEATHER_PROVIDER`: `open-meteo`. Unset: the tool is not available. No secret.

## Run it alone

This asks the real provider about Paris:

```bash
VOXSCRIBE_WEATHER_PROVIDER=open-meteo uv run python -m app.local.connectors.probe \
  weather.forecast '{"place": "Paris", "period": "tomorrow"}'
```

## Test it

The provider is a fake; no request leaves the machine:

```bash
uv run --extra dev pytest tests/tool_graphs tests/voice/unit/test_weather_and_labels.py -q
```

## What goes wrong and how to tell

- `not_configured`: the variable is not set. `unknown_provider`: it is set to something else.
- `privacy_offline`: the person's privacy setting.
- The log line `tool graph: route=weather steps=... tries=... end=...` names the steps taken. `end` is `ok`, `late`
  (8 seconds went by) or the kind of error.
- `no_such_place`: the provider knows no place by that name. Try it with its region: "London, Ontario".
- `unreachable`: no network, or the provider is down. The connector is degraded and tried again by itself.
- `provider_refused`: the provider answered with an error. A call limit is the usual reason.
- `bad_answer`: the provider's answer had another shape than expected. Compare it with `OpenMeteo` in the code.

## Change or remove it

Another provider is a class with `source`, `find()` and `forecast()`, added to `PROVIDERS`. Check its terms, its
cover and what it logs. Keep the rounding. To remove the tool, delete the record, the `weather` line in `TOOLS`,
the connector, the two files, their tests and this page.
