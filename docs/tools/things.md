# Things

## What it does

"What's in Things today?", "what's on my to-do list tomorrow?", "what are my subscriptions?", "how much do my subscriptions
cost?", "find passport in Things", "add buy milk to Things for tomorrow". Personal only. It reads, and adds one to-do after a
yes. It cannot change, complete or delete anything.

## How it works

Things is an app on the person's own Mac, which is not the computer that runs the engine. Since version 3.26 it lets other
programs on that Mac in through its own MCP server (`thingscli mcp`, a beta of its maker). The VoxScribe desktop app talks to
that server, and to the engine:

```
 the words, by rule      the tool runtime      the line                       the desktop app          Things
 things_dialog.py  -->   runtime.py     -->    devices/link.py  <-- asks --   on the person's Mac -->  its MCP server
 lists, days, prices     yes, limits, row      POST /v1/devices/link          translates and refuses   the person's lists
```

The Mac opens every connection: it asks the engine whether there is something for it, waits up to 25 seconds, and asks again.
Nothing listens on the Mac. The engine can send four requests, `status`, `list`, `find` and `add`, and the app holds the same
list and refuses anything else, so the engine cannot reach the other tools of Things (change, delete, settings).

Adding goes through the read-back of the calendar's dialog. The key of the approval goes along, and the app never adds the
same key twice. An answer that does not come is told as unknown.

"How much" is a sum by rule of the prices in the titles ("Music - $12.42"), for each rhythm the to-dos repeat in. No model is
asked, and no model is given a title.

## Files

- `app/local/voice/things_dialog.py`: the words, what is said, and the read-back
- `app/local/tools/things.py`: the requests, the check of what comes back, and the prices
- `app/local/devices/link.py`, `app/local/routers/devices.py`: the line to the person's Mac
- `app/local/tools/builtin.py`: the records `things.list`, `things.find` and `things.add`
- `app/local/tool_pages/things.py`: its page
- in the desktop app: `electron/device-link.js` and `electron/things.js`

## Inputs, outputs and limits

- `things.list`: `list` (today, tomorrow, upcoming, anytime, someday, inbox, deadlines, repeating) or `project`, a name.
  `things.find`: `query`. Out: `text`, `result_count`, `more`.
- `things.add`: `title`; `on`, a day or a day and a time where the person is; `when`, the same in words; `time_zone`.
- At most 300 to-dos in an answer, 200 characters in a title. Seven are said aloud. Time limit: 8 s.
- To-dos that repeat cannot be made.

## Permissions and what leaves the machine

Two switches, both the person's: "Allow AI apps on this Mac to use Things" in the settings of Things, and the desktop app
being open. The lists go from the person's Mac to their own engine, over the connection the app always uses, and to no provider.
Notes, checklists and ids stay on the Mac. Titles are private and untrusted: they pass the gate, the audit row keeps a digest,
and nothing of an answer is logged or stored.

## Settings and secrets

None. The token that Things makes for its web addresses is not used.

## Run it alone

What the Mac says of Things, with the engine running and its token in `VOXSCRIBE_TOKEN`:

```bash
curl -s http://127.0.0.1:8000/v1/tools/things -H "Authorization: Bearer $VOXSCRIBE_TOKEN" | python3 -c \
  'import json,sys; print([(p["label"], p["state"]) for p in json.load(sys.stdin)["guide"]["parts"]])'
```

## Test it

Against a stand-in Mac with made-up to-dos:

```bash
uv run --extra dev pytest tests/tool_pages/test_things.py -q
```

## What goes wrong and how to tell

- `device_away`: the desktop app is not open on that Mac, or cannot reach the engine. A browser is not enough.
- `not_installed`, `too_old`: Things 3.26 or later is needed.
- `off`: the switch in Things is off.
- `no_such_list`: no project or area has that name.
- `timeout`, `outcome_unknown`: Things did not answer in time. Look in Things before adding again.
- `bad_answer`: Things answered in a shape this version does not know, which an update of Things can cause.

## Change or remove it

A new phrase goes into the matcher in `things_dialog.py`, with a line in both lists of its tests: "things" is a common word.
To remove it, delete the files above, the records, the `things` line in `TOOLS`, its lines in `LOCAL_TOOLS`, the router and
`app/local/tools/listing.py`, the tests and this page. The line to the Mac stays if another service uses it.
