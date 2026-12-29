# Web search

## What it does

Looks up current facts when the person asks for them: "search for ...", "what's the latest ...", "who won ...".
Personal and IdeaScribe only.

## How it works

A rule sends the turn to the background lane. The assistant says that it is looking it up, and the turn waits up to
8 seconds for the answer. On a screen, where nobody listens to a silence, it waits until the search is over. When it comes later, or the person speaks first, it is said after a later turn. In the
personal product a plain search no longer starts a run of the agents: the lane answers in 3 to 6 seconds.

The steps are the tool's graph:

```
understand ──> do ──> check ──> write ──> say
                ^       │
                └───────┘  nothing found: once more with the telling words alone
```

- `understand` adds the month and the year to a question about something that changes.
- `write` is the reply model, which makes one or two sentences from the results. It is given them marked as untrusted, and
  today's date. A sentence with a number that no result holds is left out. When the model is too busy to answer in
  6 seconds, the first result is read out instead: "Here's the first result, from NASA: ...".
- `say` names the site: "That's from Wikipedia."

The network decision is asked before anything is queued. When it refuses, the person hears why at once.

**Two parts, both beside the engine.** [SearXNG](https://docs.searxng.org/) finds pages by asking public search engines.
[searxNcrawl](https://github.com/DasDigitaleMomentum/searxNcrawl), an MCP server, searches through it and reads pages with a browser of
its own. When searxNcrawl does not answer, SearXNG is asked directly and Ask reads what it can without a browser. No key, no account.

**Run searxNcrawl behind a closed network.** It does not refuse addresses inside a home, so a page could lead its browser there. Close the
private ranges in the container's network before it starts, with a second container that holds the network.

## Files

- `app/local/tool_graphs/web_search.py`: the steps
- `app/local/tools/web_search.py`: the search, SearXNG and the health check
- `app/local/tools/searxncrawl.py`: searxNcrawl, over `open_service()` in `app/local/connectors/client.py`
- `app/local/ask/web.py`: Ask on the web: which words leave, and reading the pages
- `app/local/pre_router.py`: which words go to search
- `app/local/turns/router.py`, `app/local/turns/background.py`: where a voice turn hands them over
- `app/local/voice/delegate_lane.py`: the background lane: cancel, change, stale results
- `app/local/reply_chain.py`: `search_answer()`, the call and the summary
- `app/local/tools/builtin.py`: the record `web.search`

## Inputs, outputs and limits

- In: `query`, at most 500 characters.
- Out: `text`, at most 20,000 characters, and `result_count`, at most 5.
- Time limit: 7 s for the search, with 6 s for the request; 30 s for the search and its summary together.

## Permissions and what leaves the machine

It is a remote tool: refused in senior care and classroom, refused when the profile turns the network off, and
refused unless the person's privacy setting is "connectors". A refused search sends nothing.

What leaves: the search words, to your SearXNG and from there to the public search engines, which see your network address. When a page is
opened its site sees a visitor from the same address. The audit row keeps a digest and a length of the words. A log line has the kind of
error and never the words.

## Settings and secrets

- `VOXSCRIBE_LOOKUP_WAIT_S`: how long a turn waits for the answer. Unset: 8. `0`: never.
- `VOXSCRIBE_SEARXNG_URL`: SearXNG. Unset: `http://127.0.0.1:8080`. No secret.
- `VOXSCRIBE_CRAWLER_URL`: searxNcrawl. Unset: `http://127.0.0.1:9555/mcp`. A loopback address. No secret.
- SearXNG must allow the `json` format: `search.formats` in its `settings.yml`.

## Run it alone

Is SearXNG there? Then one real search. With none running, the first line is `False` and the second names the error:

```bash
uv run python -c "
import asyncio
from app.local.tools import web_search
print(asyncio.run(web_search.is_reachable()))
print(asyncio.run(web_search.search('height of the CN Tower'))[:400])"
```

## Test it

No request leaves the machine:

```bash
uv run --extra dev pytest tests/tool_graphs tests/voice/unit/test_network_decision.py tests/voice/unit/test_delegate_lane.py -q
```

## What goes wrong and how to tell

- `searxncrawl: its tools are missing or take something else now` in the log: its version changed. Compare it with
  `meets_contract()` in `searxncrawl.py`.
- A list of dates ("the next eclipse") is sometimes read wrongly by the small reply model: right in 1 of 3 tries.
- `refused` with `privacy_offline`, `mode_restricted` or `profile_network_off`: the network decision.
- `failed` with `unavailable`: SearXNG did not answer, or answered with an error. A 403 means that `json` is not among
  its formats. `GET /v1/tools` shows the tool as `degraded`, and health shows `searxng: down`.
- `executed` with a `result_count` of 0: the engines gave nothing, often because they limit the instance.
- The answer never came: look at the row in `delegate_tasks`. A result older than five minutes is offered, not read out.
- The assistant answered from memory instead: the words did not match a search rule in `pre_router.py`.

## Change or remove it

New words that mean "search" go into `pre_router.py`, with a test for what must still not go there. Another search
service replaces `search()`; keep the marking, the bound and the log that names only the error. To remove it, delete the
record, the `web` line in `TOOLS`, its hand-over in `background.py`, the tests and this page.
