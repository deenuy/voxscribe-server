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

**Two providers.** `VOXSCRIBE_SEARCH_PROVIDER=firecrawl` uses the hosted server of
[Firecrawl](https://github.com/firecrawl/firecrawl-mcp-server) over MCP: no key, no account, nothing to install, and a
daily limit for each network address. Unset, or `searxng`, uses a [SearXNG](https://docs.searxng.org/) instance that
the operator runs, which asks the search engines.

## Files

- `app/local/tool_graphs/web_search.py`: the steps
- `app/local/tools/web_search.py`: the choice of provider, SearXNG and the health check
- `app/local/tools/firecrawl.py`: Firecrawl, over `open_hosted()` in `app/local/connectors/client.py`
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

What leaves: the search words. With Firecrawl they go to Firecrawl, with how many results are wanted and one fixed
sentence; how long it keeps them is not stated where we looked. With SearXNG they go to your instance and from there to
the engines it is set up with. The audit row keeps a
digest and a length of them. A log line has the kind of error and never the words.

## Settings and secrets

- `VOXSCRIBE_SEARCH_PROVIDER`: `firecrawl` or `searxng`. Unset: `searxng`. No secret.
- `VOXSCRIBE_LOOKUP_WAIT_S`: how long a turn waits for the answer. Unset: 8. `0`: never.
- `VOX_SEARXNG_URL`: the address of the SearXNG instance. Unset: `http://127.0.0.1:8080`. No secret.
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

- `failed` with `too_many_calls`: the free limit of the provider is used up. It is said, and works again later.
- `firecrawl: its search tool is missing or takes something else now` in the log: the server changed. Compare it with
  `meets_contract()` in `firecrawl.py`.
- A list of dates ("the next eclipse") is sometimes read wrongly by the small reply model: right in 1 of 3 tries.
- `refused` with `privacy_offline`, `mode_restricted` or `profile_network_off`: the network decision.
- `failed` with `unavailable`: SearXNG did not answer, or answered with an error. A 403 means that `json` is not among
  its formats. `GET /v1/tools` shows the tool as `degraded`, and health shows `searxng: down`.
- `executed` with a `result_count` of 0: the engines gave nothing, often because they limit the instance.
- The answer never came: look at the row in `delegate_tasks`. A result older than five minutes is offered, not read out.
- The assistant answered from memory instead: the words did not match a search rule in `pre_router.py`.

## Change or remove it

New words that mean "search" go into `pre_router.py`, with a test for what must still not go there. Another search
service replaces `_call()`; keep the marking, the bound and the log that names only the error. To remove it, delete the
record, the `web` line in `TOOLS`, its hand-over in `background.py`, the tests and this page.
