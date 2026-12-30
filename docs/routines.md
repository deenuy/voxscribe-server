# Routines that research

A routine is work that comes back on chosen weekdays at a time of day. One that researches looks in several places, opens every find, and
tells only what is new, in a fixed form. Personal product only. Off in code (`VOXSCRIBE_RESEARCH_ROUTINES`). A routine from before, begun in
Ask, is of the kind `web` and works as it did: one answer of Ask from its searches.

One of them can be looked after by an agent with a memory of its own: [career-scout.md](career-scout.md). The steps below are then done in that agent's process, and told from here.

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

## When it works

A routine works at one time of the day on chosen weekdays, in a time zone of its own. That is all a schedule can say: `cron` takes one
minute and one hour with weekdays, such as `0 8 * * 1-5`, and any other line of cron (every five minutes, two hours, days of the month) is
refused with 400.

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

## What is left out by rule

| Why | When | In the closing line |
|---|---|---|
| `closed` | its board does not list it any more, or the page says so | closed |
| `citizens_only`, `junior` | the instruction asks to leave these out, and the page or the title shows it | for US citizens only, too junior |
| `stale` | the instruction asks for what is recent, and the posting is older than 90 days | too old |
| `other_place` | the instruction names a region of `places.py`, and the posting names only other places; or it is remote without a place and the instruction does not allow remote | in another place |
| `did_not_fit` | the local model says no, or, when it is busy, the title shares no word with the searches | not a match |

A visa is "sponsorship offered" or "no sponsorship" only when the page says so in a sentence of its own; a page that says both is in
doubt and is told as "not stated". The place is the board's own: its word for the workplace (hybrid, on site, remote) comes before its yes
or no to "remote". A date of another year is told with its year. The intro names the time between the first and the last opening.

## The form

`output_template` holds the lines of the result. The line with `{url}` or `{title}` comes once for each find; the lines before and after it
come once. Places: `{title}`, `{company}`, `{url}`, `{pay}`, `{equity}`, `{builds}`, `{stage}`, `{location}`, `{visa}`, `{posted}`, and
around the finds `{intro}`, `{closing}`, `{count}`, `{date}`, `{name}`. Empty: the usual form.

## Tries and failures

A time that could look at nothing (the search did not answer, `search_unavailable`, or not one search found a page, `search_empty`) is tried again after a quarter of an hour, three times within two hours. Then it is noted as failed with a
code, and the person is told once: not again while the following times fail too. A time that the person asked for is not tried again.

## A stop in between

What a time found is kept whole in one step (`looked_at`), and then told: what was seen, the conversation, the notification, the end.
Each of these is done once, so a time that is taken up again after a stop looks for nothing twice and tells nothing twice. After a start
of the engine the newest time without an end of each routine is begun again, once, also one that the person had started; every other one,
and one beside a later time that ended, gets its end with the error `interrupted`. Nothing is taken up in the trial space, where nothing is due.

## Said aloud

`spoken.py` makes every sentence by code from the finds as they were kept: no address, no symbol, money as one says it
("220 to 290 thousand dollars"), the first three in at most 70 words. `dialog.py` is asked before any model:

| The person says | Vox |
|---|---|
| yes, "read them", "later" after "want to look?" | opens it in the app, says the first three, or leaves it unread |
| "tell me more about the second one", "skip that", "save it" | says more of that find, or marks it (`saved`, `skipped` in `GET .../runs`) |
| "what routines do I have?" | their names, when each runs, which is paused |
| "did my job search run?" | when it last ran and what came of it |
| "tell me the results of my job routine" | the first three of its last time with something new |
| "pause my job routine" | reads it back and pauses only after a clear yes |

A routine is made in the chat or in the app, not by voice. `POST /v1/routines/{id}/run` with `{"announce": true}` lets Vox say that the
result is in although the person started it: as soon as nobody speaks, without the gate of the check-ins.

## Routes

`GET` and `POST /v1/routines`, `GET`, `PATCH` and `DELETE /v1/routines/{id}`, `POST /v1/routines/{id}/run`, `GET /v1/routines/{id}/runs`,
`POST /v1/routines/{id}/seen`, `POST /v1/routines/{id}/runs/{number}/mark`. In the trial space (`X-VoxScribe-Trial: 1`) a routine can be made and run once; nothing is ever due there.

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
It judges a place by rule only for the regions it knows (`places.py`); any other place and the field are the local model's yes or no.

## The usual form of a result

`app/local/ask/routines/roundup.py` writes it, by code, from the finds as they were read: a sentence before (how many, that each posting was opened and is up, how many are older
than the days that count as fresh), one line for each find, and what was left out. In the chat it is the block `roundup` (`app/local/answer_blocks.py`), with the page behind the
title and a mark for its site. What a page does not state is left out; of visas it says "no visa details". A routine with a form of its own (`output_template`) keeps that.

With kinds of role in the instruction ("founding engineer, head or VP of engineering"), only postings whose title names one of them are opened.

**Y Combinator** (`yc.py`): its public job pages, which its robots.txt allows. Pay, equity, visa, experience and batch are fields there. A page says "about 2 months" and no day, so the
date of such a find is as near as that.
