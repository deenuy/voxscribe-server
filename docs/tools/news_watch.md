# News watch

## What it does

Holds on to one event that the person asked about ("watch the news for the CEO of Example Robotics resigning"), looks again and
again without being asked, tells the first sign, tells when it is confirmed, and ends. Personal product only.

## How it works

```
"watch the news for ..."  ──>  read back  ──>  yes  ──>  row  ──>  first look  ──>  "I have started."
                                                                      │
      timing.py calls look(id, number) at its time, also after a restart, and never two at once
                                                                      │
   sources ──> about the subject and the event? ──> new? ──> a local model reads it, code checks ──> levels ──> outbox ──> the person
```

- The request, the orders ("stop watching", "every hour") and the questions ("what are you watching?") are matched by rules. No model
  starts, ends or answers for a watch.
- The first answer of a source is its baseline. What is in it is only told when it says that the event has happened already.
- A look that finds nothing new asks no model. A new text is read by the model for Ask (`VOXSCRIBE_ASK_CHECK_MODEL`, or the ones it
  falls back to). It names the sentence it rests on, and code looks whether that sentence is in the text. Without it, or without a
  model, the text is told as "not checked".
- Levels: a first sign; several sources that do not copy one another; confirmed, by a source of record. Each is told once. Only the
  last one ends the watch. For a day after that the sources of record are read for a denial.
- One look is one transaction. After a stop in the middle it is made again, and nothing is told twice.

## Files

- `app/local/responsibilities/timing.py`: when. An interface of three calls, with a table and a lease behind it
- `app/local/responsibilities/look.py`: one look, `look(app, watch_id, number)`
- `app/local/responsibilities/sources.py`: the sources, their terms, fetching, feeds
- `app/local/responsibilities/judge.py`: what a text says, and which texts are copies
- `app/local/responsibilities/words.py`, `events.py`, `questions.py`: the rules for words
- `app/local/responsibilities/dialog.py`, `report.py`, `lines.py`, `tell.py`, `service.py`, `store.py`
- `app/local/tools/watching.py`: the records `watch.start`, `watch.stop`, `watch.change`, `watch.look`
- `app/local/routers/responsibilities.py`, migration 047

## Inputs, outputs and limits

- Every ten minutes unless the person says otherwise; never more often than every five for a source outside this machine.
- One request at a time to a host. After an error a source is left alone for 1, 5, 15 and then 60 minutes, or for as long as it asks.
- At most 50 watches. An answer over 3 MB is refused, and so is a feed with declarations of its own.
- Six new texts of one look are read by the model, in 30 seconds at most. The others are told as "not checked".

## Permissions and what leaves the machine

`watch.look` is a remote tool: refused in senior care and classroom, when the profile turns the network off, and unless the person's
privacy setting is "connectors". What leaves is the subject and words for the event, to GDELT. The other feeds are the same for
everyone, and nothing of the watch is sent to them. No name, address or place of the person, no account and no key.

| Source | What allows it | Limits | Checked |
|---|---|---|---|
| GDELT, search over the world's news | free for any use when it is named, as the Registry of Open Data on AWS quotes its terms | one request every 5 seconds; 13 to 15 seconds for an answer | the limit and the time by a request; GDELT's own page of terms could not be opened |
| NPR, business news | its feed says "For Personal Use Only" | none stated | the feed; not NPR's page of terms |
| The company's own page | the person gives its address | as its owner states | no |

Left out: Google News and Bing News feeds (only for showing results in a feed reader), PR Newswire (no automated access), GlobeNewswire
(refuses it), SEC EDGAR (asks for a contact address in each request).

## Settings and secrets

- `VOXSCRIBE_WATCH_SOURCES`: `gdelt,npr` when unset; `none` for none of them.
- `VOXSCRIBE_WATCH_FEEDS`: feeds the operator adds, `name|address` or `name|address|record`, with semicolons between them.
- `VOXSCRIBE_WATCH_EVERY_S`: 600 when unset.
- `VOXSCRIBE_WATCH_JUDGE`: `none` lets no model read what was found.

No secret.

## Run it alone

With a feed of your own on this machine, for example a folder with `news.xml` in it and `python3 -m http.server 8099 --bind 127.0.0.1`:

```bash
VOXSCRIBE_WATCH_SOURCES=none VOXSCRIBE_WATCH_EVERY_S=10 \
VOXSCRIBE_WATCH_FEEDS="Lark Daily|http://127.0.0.1:8099/news.xml" \
uv run voxscribe-engine --providers fake --port 0 --data-dir /tmp/voxscribe
```

## Test it

```bash
uv run --extra dev pytest tests/responsibilities -q
```

## What goes wrong and how to tell

- `privacy_offline`: the person's privacy setting. The watch stays and says that it could not look.
- A source is `failing` on the Agents screen with a code: `status_429` (asked too often), `timed_out`, `unreachable`, `bad_answer`,
  `not_allowed` (an address on a private network, or one that is not https).
- `look: id=... outcome=...` is the log line of each look, with counts and no words. `no_source` three times in a row makes the watch
  `failing`; a day of it is told once.
- Nothing is found though it is in the papers: open the watch. What was left out is listed with its reason. GDELT finds titles only in
  English here, and only where the subject's name stands as it was given.

## Change or remove it

A source is an entry in `BUILT_IN` (sources.py). Read its terms first and write down here what allows it. Another way of keeping the
times is a class with `wake`, `drop` and `known` (timing.py) that calls `look`; put it on `app.state.watch_timing`. To remove the tool, delete
the package, the records, the lines in the router and in `app.py`, the page and this file.
