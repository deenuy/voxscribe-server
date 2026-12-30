# Tools: a runbook for developers

What the assistant can do besides talk: work out a sum, set a reminder, look something up. One page per
tool is listed in [the index](#index). This page is what they have in common.

Every command here runs from the root of a clean checkout after:

```bash
uv sync --extra dev
```

Some need a local PostgreSQL. Those use the test database, which this creates (safe to repeat; it uses
`VOXSCRIBE_TEST_DATABASE_URL` when that is set):

```bash
make test-db
```

## How a tool call travels

```
 the person's words
        |
        v
 the router and a matcher,      app/local/turns/router.py, app/local/turns/local_tools.py,
 by rule (no model picks a      app/local/voice/reminder_dialog.py, app/local/pre_router.py
 tool in a voice turn)
        |  tool name + arguments
        v
+------ the tool runtime ------------------------------ app/local/tools/runtime.py ------+
| 1 the record      is this tool known?                 builtin.py, spec.py, registry.py  |
| 2 may it run?     product mode, then the network decision for a remote tool  network.py |
| 3 confirmation    a tool that asks runs only on the turn that said yes                  |
| 4 arguments       checked strictly; nothing is repaired                                 |
| 5 the executor    bounded by the time limit                                             |
|       |                                                                                 |
|       +-- in the engine: a function                                                     |
|       +-- a tool server: a process of its own         app/local/connectors/             |
| 6 the result      checked against the record's result schema                            |
| 7 the audit row   one per call, whatever happened     audit.py, table tool_calls        |
+--------|--------------------------------------------------------------------------------+
         v
 a scripted line, filled from the checked arguments and the result
         |
         v
 the response gate, then the voice. A line that claims something was done passes only when
 this turn has a receipt: an `executed` row of a write.
```

A refusal at any step runs nothing, writes a row with the reason, and has its own scripted line. An error
message, a log line and an audit row never hold what the person said or what came back.

See the whole path for one sum, with the audit row it leaves. The database is a fake in memory:

```bash
uv run --extra dev python - <<'EOF'
import asyncio
from app.local.tools import builtin, calc, runtime
from tests.voice.unit.tool_fakes import ToolPool, load_profile, make_app

async def main():
    pool = ToolPool()
    app = make_app(pool, profile=load_profile("personal"))
    context = runtime.CallContext(session_id="s1", turn_id="t1")
    expression = calc.match("what is 18 percent of 240")
    done = await runtime.call(app, builtin.CALC, {"expression": expression}, context, calc.execute)
    print(done.status, "|", done.line)
    print({k: pool.tool_calls[0][k] for k in ("tool", "status", "args", "error_code", "duration_ms")})

asyncio.run(main())
EOF
```

## The graph of a tool

A tool whose question can miss a detail, or that may need a second try, has a graph (LangGraph). They all have one shape,
in `app/local/tool_graphs/shape.py`:

```
understand ──> do ──> check ──> say
    │           ^       │
    │           └───────┤  once more, another way
    └──> ask <──────────┘  one missing detail, asked once
```

- Each step is a function of the tool. By default none asks a model; a tool that does says so on its page.
- `do` calls the tool runtime, so a graph can never do what the tool's record does not allow.
- The number of steps and the time are bounded. Whatever fails, the person hears a sentence.
- A question that waits for its answer is dropped by any other words and never holds the conversation up.
- LangGraph is imported in one module, `app/local/graph_library.py`, with its hosted tracing forced off.

To add one: write `tool_graphs/<tool>.py` with a `GRAPH`, add it to `GRAPHS` in `tool_graphs/desk.py`, and draw its steps on
the tool's page. A tool may add steps of its own with `more`.

| Tool | Graph |
|---|---|
| Weather | [weather.md](weather.md) |
| Web search | [web_search.md](web_search.md) |
| Added connectors | [added_connectors.md](added_connectors.md) |

The other tools still answer in one call (`app/local/turns/local_tools.py`).

## What an answer looks like on a screen

An answer is sentences, and for a screen also `cards` (`app/local/cards.py`). A card is made by rule from what the tool returned,
never from the sentences and never by a model. A client draws each `kind` and shows the sentences for one it does not know.

| `kind` | What it is | Filled in |
|---|---|---|
| `books` | one book with the fact that was asked for, or several, or the closest | `app/local/agents/library/steps.py` |
| `passages` | pages and passages with their book and page, and the answer written from them | `library/steps.py`, `library/desk.py` |
| `outline` | the chapters of a book | `library/steps.py` |
| `agenda` | calendar entries | `app/local/voice/apple_dialog.py` |
| `checklist` | reminders, to-dos, promises; with `toDo: false` timers and what is remembered | the dialog of each, `chief_of_staff/voice.py`, `memory_store/recall.py` |
| `preview` | something that waits for a yes | `app/local/tools/runtime.py` |
| `weather` | the numbers of a forecast | `app/local/tool_graphs/weather.py` |
| `links` | pages on the web, https only, and the answer written from them | `app/local/tool_graphs/web_search.py` |
| `value` | one figure: a sum, or how long is left | `app/local/tools/calc.py`, `voice/reminder_dialog.py` |
| `note` | a text of the engine's | `app/local/tool_pages/` |
| `trouble` | the tool did not answer; `reasonCode` says why | `app/local/tools/runtime.py` |

A list with no items means that nothing was found. Every word from outside (`Title`, `Text`) is put to the response gate before the
card is sent: a title that may not be said becomes "something I can't read out", and such a text is left out. Lists and texts have
a limit. A turn's cards come with `screen: true` and are not stored. A run's cards come with `GET /v1/runs/{id}/result`; they are in
the run's working state beside what the run read, for seven days at most, and never in its row, the journal, an audit row, a trace or a log.

## A tool's own page

`about` of `POST /v1/voice/turns` is the id of the tool whose page the words were typed on (`app/local/turns/about.py`). On the
library's page "Who wrote Hamlet?" is about a book, and on the weather's a town is a question. It only narrows: the same rules
and permissions hold, that tool answers or nothing does, and nothing goes to the web in its place.

## A built-in tool and an MCP server

| | Built-in tool | MCP server |
|---|---|---|
| Runs | as a function inside the engine | as a process of its own, started by the engine |
| Used for | what a voice turn needs at once | what reads another system, or what a background run calls |
| Talks to the engine by | a function call | the Model Context Protocol over standard input and output; no port is opened |
| Sees | the engine's memory | only the variables its connector names, never the engine's token or database |
| When it fails | the call fails | the process is stopped and started again after a delay that grows; the engine carries on |
| Code | `app/local/tools/` or `app/local/voice/` | `app/local/connectors/servers/` |

Both have the same record, and both go through the same runtime. A server is only another way to run step 5.
The calculator is both: a function for a voice turn, a server for a background run.

A third form is a service that somebody else runs on the same machine, such as the book library. The engine is only
a client of it: it never starts, stops or configures it. It has a record and goes through the runtime like the rest.

How the engine treats a server (`app/local/connectors/`):

- `catalog.py` names each server, its tools and a digest of each tool's definition as it was approved. A tool
  the catalog does not name is never offered. One whose name, description or schema changed is disabled.
- `supervisor.py` starts one process per connector and tenant at the first call, checks the server's list
  before every call, stops an idle process after five minutes, and leaves none when the engine stops.
- `client.py` starts the process with exactly the variables named, throws its error output away, and ends it
  when one message is larger than one mebibyte.
- `services.py` visits a service: it reads the credential from the person's encrypted settings, connects to the
  loopback address, checks the tool list against the catalog, makes the call and leaves. What failed is remembered
  for a while, so that the same call is not sent again unchanged.
- `executor.py` joins them to the runtime. `run()` makes a call, `offered()` lists what may be used,
  `health()` gives each connector's state.

A result marked `untrusted_result` in the record is text from outside. Whoever puts it before a model wraps it
as untrusted first, with `wrap_untrusted()` in `app/local/turns/untrusted.py`. The executor bounds it and does not
wrap it.

## Add a tool

1. Write the record in `app/local/tools/builtin.py`: name (`family.action`), summary, arguments, result, side
   effect, confirmation, products, network class, lane, time limit, scripted lines, what the audit row keeps,
   and the labels `untrusted_result`, `private_result` and `sends_composed_text`. A missing field stops the
   engine at start-up and names the field.
2. If the first part of the name is new, add a line to `TOOLS` in the same file: id, name, summary and group.
   For a tool that leaves the machine, `sends` says in plain words what leaves and to whom; the index below
   repeats it. This is what `GET /v1/tools` shows. There is no other list to update.
3. Write the executor: an async function that takes the checked arguments and returns the result's fields. It
   raises `ToolFailed("a_code")` when it cannot. Codes only, never a person's words.
4. Decide what calls it. In a voice turn a rule does: write a matcher that takes only what it is sure of, and for a
   tool that answers at once add a line to `app/local/turns/local_tools.py`.
5. For a tool server instead of a function: put the server in `app/local/connectors/servers/`, and add a
   `Connector` to `catalog.py` with its module, its tools, the variables it needs, and the codes its errors
   stand for. For a service that somebody else runs, set `service=True` and add its name to
   `app/local/connector_secrets_catalog.py`. `tests/connectors/test_catalog.py` prints the digest to approve when the one there is wrong.
   A new variable is read by `Config` with no other change.
6. Write `docs/tools/<id>.md` with the headings every page here has, and add it to the index.
   `tests/test_tool_docs.py` fails until you do.
7. Test at least: a refusal in each product that may not use it, bad arguments, a failure, a timeout, and that
   no argument or result reaches a log. Then export the contract if a route changed:

```bash
uv run python -m contract.export
```

## Debug a tool

What is configured, and which tool each server serves. It starts nothing:

```bash
uv run python -m app.local.connectors.probe
```

One call to a real server process, without the engine:

```bash
uv run python -m app.local.connectors.probe calc.evaluate '{"expression": "240 + 18%"}'
```

The probe skips the runtime: no product mode, no network decision, no audit row. Use it to tell a broken
server from a refused call.

The engine by itself, in a schema made for this, with no models:

```bash
psql voxscribe_dev -c 'CREATE SCHEMA IF NOT EXISTS try'
VOXSCRIBE_DATABASE_URL='postgresql://localhost:5432/voxscribe_dev?options=-c%20search_path%3Dtry,public' VOXSCRIBE_PROVIDERS=fake \
  uv run python -m app.local.engine --port 8123 --no-auth --data-dir /tmp/vox_try > /tmp/vox_try.log 2>&1 &
curl -s --retry 40 --retry-delay 1 --retry-all-errors http://127.0.0.1:8123/v1/tools
```

`--no-auth` is for this machine and this moment. A real engine wants `Authorization: Bearer <token>` on every
route except health.

Each call's row says what happened and why. Read codes and durations, not contents:

```bash
psql voxscribe_dev -c "SELECT called_at, tool, connector, status, error_code, duration_ms
  FROM try.tool_calls ORDER BY called_at DESC LIMIT 20"
```

With tenant isolation on, each person's rows are in a schema of their own. Clean up:

```bash
pkill -f "app.local.engine --port 8123"
sleep 5
psql voxscribe_dev -c 'DROP SCHEMA try CASCADE'
rm -r /tmp/vox_try /tmp/vox_try.log
```

| `status` | What it means |
|---|---|
| `executed` | it ran. For a write, this row is the receipt |
| `proposed`, `declined` | it was read back; it got no yes |
| `refused` | not in this product, not on this network setting, or the tool is disabled. `error_code` says which |
| `invalid_args` | an argument was missing, unknown or out of range. `error_code` names the field |
| `failed`, `timed_out`, `cancelled` | the executor did not finish. `error_code` has its code |

| `reasonCode` in `GET /v1/tools`, or `reason` in health | What to do |
|---|---|
| `mode_not_allowed`, `mode_restricted` | nothing: this product does not have the tool |
| `profile_network_off` | the product profile turns the network off |
| `privacy_offline` | the person turns on connectors in Settings |
| `not_configured` | set the variable that the tool's page names, and start the engine again |
| `no_secret`, `key_lost` | the person enters the credential on the Tools screen |
| `credential_refused` | the service did not accept the credential, or it was withdrawn. Its owner makes a new one |
| `not_running` | the service does not listen. Whoever runs it starts it; the engine uses it again by itself |
| `wrong_address` | the address is not on this machine, or the service does not answer to that name |
| `too_many_calls`, `allowance_used` | wait: a minute, or up to a day |
| `keychain_unavailable`, `no_keychain` | the engine cannot open its encrypted settings on this machine |
| `not_installed` | `uv sync --extra connectors` |
| `device_away`, `not_installed`, `too_old`, `off`, `no_such_list`, `not_trusted` | [the page of Things](things.md) |
| `helper_absent`, `helper_untrusted`, `not_permitted`, `not_this_person`, `bad_answer` | [the calendar helper's page](apple-calendar-and-reminders.md) |
| `not_started` | nothing has called it yet, or its first start is still going on |
| `unreachable` | what the tool depends on does not answer |
| `failed_to_start`, `start_timeout` | run it alone with the probe |
| `stopped_answering`, `timeout`, `result_too_large` | the process crashed, hung or said too much, and was replaced |
| `tool_changed`, `tool_missing` | the server no longer matches the approved digest. Read the change first |

In the engine's log, look for lines that start with `tools: call` and `connectors:`.

## Index

| Tool | Runs | Leaves the machine |
|---|---|---|
| [Calculator](calculator.md) | in the engine, and as a tool server | nothing |
| [Weather](weather.md) | tool server | The place you ask about, to Open-Meteo |
| [Google Maps](google_maps.md) | Google's MCP server | What you look for, the time you want, and your town or a saved address, to Google |
| [Book library](book_library.md) | a service on this machine | nothing |
| [Reminders](reminders.md) | in the engine | nothing |
| [Timers](timers.md) | in the engine | nothing |
| [Memory](memory.md) | in the engine | nothing |
| [Commitments](commitments.md) | in the engine | nothing |
| [Morning brief](morning_brief.md) | in the engine | nothing |
| [Apple Calendar and Reminders](apple-calendar-and-reminders.md) | in the engine, over a helper app on the same Mac | nothing |
| [Things](things.md) | in the engine, over the desktop app on the person's own Mac | nothing |
| [Added connectors](added_connectors.md) | a server the person added | What you ask of it, to the server you added |
| [Web search](web_search.md) | in the engine | The words you ask to look up, to public search engines |
| [News watch](news_watch.md) | in the engine | The company or person and the event you asked for, to the news sources it named |
