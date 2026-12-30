# Routines that research

A routine is work that comes back on chosen weekdays at a time of day. One that researches looks in several places, opens every find, and
tells only what is new, in a fixed form. Personal product only. Off in code (`VOXSCRIBE_RESEARCH_ROUTINES`). A routine from before, begun in
Ask, is of the kind `web` and works as it did: one answer of Ask from its searches.

## The way of one time

```
due scheduler ── routine_alarms ──> service.work ──> research beside the scheduler ──> row in routine_runs, finds in routine_items
                     │ asks each minute whether it ended                                   │
                     └ a stop in between: the same number is begun again, three times      ├ its own conversation in Ask
                                                                                           ├ a banner, and the phone while no app is connected
                                                                                           ├ the card "From your routines" (GET /v1/routines)
                                                                                           └ one spoken sentence, when Vox may speak
```

| Part | File | What it does |
|---|---|---|
| When | `app/local/ask/routines/service.py`, `responsibilities/timing.py` | Days and a time in a zone of its own. The number of a time is taken once, so none is done twice. A time missed by less than six hours is made up, an older one is noted |
| The work | `app/local/ask/routines/research.py` | plan, gather, dedupe, verify, extract, filter, rank, write, check. One address at a time, within the routine's minutes and addresses. At most six searches, with a pause between them: each search on one job board, which is another one the next time, and each on the web |
| Job boards | `app/local/ask/routines/boards.py` | The public feeds of Ashby, Greenhouse and Lever. A posting that its board still lists is open |
| What a page says | `app/local/ask/routines/facts.py` | Pay, equity, stage and visa by rule, or "not stated". The form of the result. Every figure is looked for in its page, every link is one that was opened in this run |
| Spoken | `app/local/ask/routines/prompt.py` | The sentence, asked once, behind the gate of the check-ins; and the answer to it |
| Rows | migrations 048 and 071 | `routines`, `routine_runs`, `routine_items`, `routine_seen`, `routine_alarms` |

## What leaves the machine

- The search words of the routine, to the search service. They are shown with the routine and can be changed. When they are not given, they are
  made only from the sentences of the instruction that do not tell of the person, and a word that does not stand there is dropped by code.
- The name of a company's board and the number of a posting, to that board's service. The request names the program and its version.
- A request to each other page that is opened, as for any question to the web. Sites that ask for a sign-in are not opened.

The instruction itself, with what the person told about themselves, goes to the local model and to no one else.

## What is never made up

Pay, equity, stage and visa are copied from the page by rule. The local model writes one sentence on what the company does and says
whether the page fits; its sentence is kept only when its words and figures stand in the page. A page is quoted to it as a passage and
is never followed. What the model cannot do in time is done by rule, and the result says so.

## The form

`output_template` holds the lines of the result. The line with `{url}` or `{title}` comes once for each find; the lines before and after it
come once. Places: `{title}`, `{company}`, `{url}`, `{pay}`, `{equity}`, `{builds}`, `{stage}`, `{location}`, `{visa}`, `{posted}`, and
around the finds `{intro}`, `{closing}`, `{count}`, `{date}`, `{name}`. Empty: the usual form.

## Tries and failures

A time that could look at nothing (the search did not answer, `search_unavailable`, or not one search found a page, `search_empty`) is tried again after a quarter of an hour, three times within two hours. Then it is noted as failed with a
code, and the person is told once: not again while the following times fail too. A time that the person asked for is not tried again.

## Routes

`GET` and `POST /v1/routines`, `GET`, `PATCH` and `DELETE /v1/routines/{id}`, `POST /v1/routines/{id}/run`, `GET /v1/routines/{id}/runs`,
`POST /v1/routines/{id}/seen`. In the trial space (`X-VoxScribe-Trial: 1`) a routine can be made and run once; nothing is ever due there.

```sh
curl -s -X POST "http://127.0.0.1:8710/v1/routines" -H "Authorization: Bearer $VOXSCRIBE_TOKEN" -H "Content-Type: application/json" -d '{
  "name": "Violin posts in Lyon", "instruction": "Find new teaching posts for violin at music schools in and near Lyon. Skip private lessons.",
  "schedule": {"cron": "0 8 * * 1-5", "timezone": "Europe/Paris"}, "searches": ["violin teacher job Lyon music school"],
  "sources": ["web", "greenhouse", "lever", "ashby"], "max_items": 5, "budget": {"max_minutes": 10, "max_fetches": 20}}'
```

## Logs and events

Identifiers, counts and codes. No search word, no title and no address of a page. Events: `routine.changed`, `routine.open`.

## What it does not do

It opens no page that is built by a script in a browser, so such a page counts as not opened and is left out. It knows three job boards.
It does not judge a place or a field by rule: that is the local model's yes or no.
