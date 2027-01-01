# Ask VoxScribe

One question, answered from what the person keeps and from the reading tools they connected. Every sentence has the number of
the place it comes from, and each is compared with that place before the answer is called finished.

The graph, the prompts, the checks and the live answers are copied from Bookhound (Apache License 2.0, see `NOTICE`). Where
it looks is VoxScribe's own.

    plan -> act <-> reflect -> write <-> verify -> saved and shown -> suggest

Code picks the path, and does what it can prove. A model does the rest. At most 5 parts, 4 calls in a plan of a model, 2 more
rounds, 14 places, 1 revision and 180 seconds. A call of a model has what is left of that time, with a minute kept for writing
and half a minute for checking.

## What a model is asked

A model here writes 13 to 30 words a second, so what it does not have to write is what makes an answer quick.

| Question | Plan | Is something missing | Answer | Check |
|---|---|---|---|---|
| one list answers it whole: "what do I have tomorrow", "what did I promise" (`rules.py`) | code | | code reads the list out | code: every line is an entry of the list |
| the library's records answer it: chapters, authors, pages, "do I have", books by or on (`shelf.py`, with the assistant's own rules) | code | | code writes the list | code |
| what one book says | code: that book first, then others, named as others | | model | model |
| something in one list: "when is my dentist appointment" | code | | model | model |
| it stands alone: "what is a data race and how do I find one" | code: every place that holds text at once, for each part | code, when a passage has 60% of a part's words; else one call for all open parts | model | model, all sentences in one call |
| all others: a word such as "my", a time, or something said before | model, up to 4 short lines. The question itself is looked for meanwhile | the same | model | model |

A part is judged once. When it is not covered it is searched for once more, by its own words; nothing new makes it an open gap, and
so does the writer's last line `NOT_FOUND:` with the numbers of the parts that no passage speaks of. Code takes that line out and
tells the reader ("Not found: ..."). A step that did not finish says so.

Steps answer in lines (`lines.py`), not in JSON: a plan of 200 tokens is now 30 to 80, a check of a sentence two or three. Every
call that has passages begins with the same sentence and the same passages, which the model server then knows already. All ask for
the context of `VOXSCRIBE_LLM_NUM_CTX`, as the runs of the agents do; summaries and `/v1/chat` name none and get the server's own.
Suggestions have 60 tokens, are not begun while somebody talks, and end when a new question comes.

## A message that is sent twice

The app gives each message an id (`messageId` of `POST /v1/ask`), and it is the id of its run. When the connection goes before the app heard anything, it cannot
know whether the message arrived, so it sends the same one again. The run that exists is then told: from its first event while it is made and for two minutes
after, later its kept answer. Nothing is looked up, searched or done a second time, also when a card's option was pressed. One that a stop of the engine cut off
ends with `error` and the code `cut_off`: what it was doing may have been done, so only the person asks again. `messageIds` of `GET /v1/ask` says that the
engine knows these ids. A message without one is a new question each time, as before.

## Where it looks

| Source | Tool of the plan | What is read |
|---|---|---|
| Recordings | `search_recordings` | what was said, 30 seconds around it; notes and summaries |
| Documents | `search_documents` | the index of the sources, by words and by meaning |
| Ideas and projects | `search_ideas` | ideas, descriptions of projects |
| Conversations | `search_conversations` | what the person said to the assistant. Its answers are not evidence |
| a project's own things and memory | `search_project`, `recall_project_memory` | in a session of a project only, and first (`docs/projects.md`) |
| all four | `search_own` | the default. It costs nothing, so code adds it to a plan that has none of them |
| Book library | `search_passages`, `search_library`, `get_outline`, `read_pages` | through the connector's four tools only |
| Apple Calendar | `read_calendar` | the events of the days the words name ("next week"); the next 30 days when they name none |
| Apple Reminders | `read_apple_reminders` | what is open |
| Things | `read_things` | one of its lists, or open to-dos with a word |
| Reminders, commitments, memory | `read_reminders`, `read_promises`, `recall_memory` | what is to come, what is open, what the person asked to remember |
| Earlier questions | `recall_answers` | a hint for the plan. It can not be cited |

**About the person.** Outside a project the first look also brings what the person told VoxScribe about themselves
(`person.py`), whoever made the plan. It is begun with the other searches, asks no model, and what it has when they are done is
taken: nobody waits for it. At most three items, in places of their own at the end, so that no source loses one. An item fits when
it has a third of the question's telling words or is near in meaning, and half of them when the question is not about the person.
There is no such look when one list answers whole, when their library is asked for, for the files of a question, and when Memory is
off or was not chosen. Alone it never counts as enough: the other searches go on as without it.

All of them only read, and a tool's call goes through the tool runtime: permission, network decision, time limit, audit row.
To add a source, write its file in `app/local/ask/tools/` and list it in `TOOLS`. Its name, state and reason come from
`GET /v1/tools`; nothing is written down twice.

**Files of the question.** `files` of `POST /v1/ask` names sources that are ready, ten at most. Code puts them first
(`files.py`, `search_files`) and the step says so. The rest is looked in for a part they do not cover, unless the question is
about the file itself ("sum this up"): then six places from all over it are read, which is little for a long document. What the
person chose beside them is looked in with them. What stands in a file is a passage: it plans nothing.

A list, such as a week of the calendar, is one place: whole, in order, and counted by code. A sentence that counts its entries is
compared with that count without a model. The model gives words; code makes the days (`voice/spoken_time.py`).

Not read yet: web search, the weather and MCP servers the person added. A question that names one is told so. Notes that are not
part of a recording, tasks and mail are not read either.

**What cannot be used is said by code.** What is connected is looked up for each question. The plan is given what can be used
and what exists and cannot. When a question needs the latter, the person reads why (`reasons.py`), for example "The Book library
connector is not configured. You can set it up in Tools.", and no other source stands in for it.

**It changes nothing.** "Add a meeting" gets one sentence that sends the person to the assistant.

## The library's allowance

The connector gives a key 30 calls a minute and 100,000 characters of text in 24 hours; a passage is up to 1,200.

| Question | Most characters | Of a day |
|---|---|---|
| one part: one search of four passages | 4,800 | 5% |
| up to three parts: a search for each, then one more for a part that is open | 16,800 when nothing is found twice, never over 20,000 | 17% to 20% |
| a sentence on a cut passage that is doubted | 4,000 for its page, two pages at most | 4% to 8% |
| a citation that is opened | 4,000, once in half an hour | 4% |

A search is made once in a conversation. Past 60,000 characters a day a call asks for two passages, near the end for
as many as still fit, and whole pages are read for a check only. Two passages that say the same take one place. When the service says that the day's text is used up, it is not asked again for an hour and the answer says so.

## What an answer may not do

- Show a part as the whole. A list is counted; an answer has ten of its lines (25 chapters), says how many more there are, and the page
  reads all of it again on request (`checks.rest`, `GET .../sources/1`). A page of a book is shown the same way and not kept.
- Drop the word that was asked about. Words such as "book" or "say" find nothing by themselves (`own.py`).
- Take a question for evidence. What the person only asked or asked for is left out of their conversations, and those are searched
  only for a question about themselves.
- Speak of "the passages". Code takes such a sentence out and tells what it names as not found.
- Say that no book is on a subject when a page speaks of it: then those pages are named.

## What is kept

`ask_runs`: question, answer, steps, checks, gaps, notices, and for each source its kind, number, title, page and section. Not the text
of a passage: a citation reads it again, and the place on a book's page is found by a digest of its first and last words.
`ask_searches`: words that were searched for. `ask_library_reads`: how many characters, and when. All three are the tenant's,
and an erase and an export cover them. No question, passage or answer is in a log or a trace.

## Settings

| Name | What it does |
|---|---|
| `VOXSCRIBE_ASK_MODEL` | the model that plans and writes. Empty: `VOXSCRIBE_LLM_MODEL` |
| `VOXSCRIBE_ASK_CHECK_MODEL` | the model that checks. Empty: the same one, which can miss its own mistakes |

Both have to be on the engine's own machine, and neither may be the model that answers the person. A call waits for up to 20
seconds while the assistant is answering somebody.

## How it does

`python -m evals.ask --models <address>` asks 29 questions about an invented town, with passages cut at 330 characters. On a home
server that others use too, `gemma4:12b`, 2026-12-28:

The first 22 of them:

| | Before (22 questions, once) | After (11 of them, once) |
|---|---|---|
| Seconds to the answer, typical and most | 24 and 54 | 5 and 12 |
| Calls of the model for a question | 5.2 | 3.7 |
| Longest call | 31 s | 4 s |
| Sentences backed | 43 of 45 | 19 of 19 |
| Questions with a part nobody answers that said so | 6 of 6 | 6 of 6 |

Two of the eleven were asked again after a fault they showed was put right, and count with their second answer; those two were
quicker for it, because the server still knew their passages. The server was not equally busy both times: it wrote about 30 words a
second in the second run. The library is very small, and the figures are the checking model's own opinion of the writing model.

The numbers of a check say "backed by the passage it cites". They do not say that the passage is right.

### Answers from the web

A question of Ask that goes to the web reads the three pages that fit it best for each search (one page of each site), gives the
writer passages of 1,100 characters at most, writes at most 320 tokens (`web_write` v2: a short version and at most three points),
and checks each statement against the passages it cites. A routine keeps its own limits. A page that takes more than 4 seconds is
told by its excerpt, and a browser is asked only when no page could be read.

Ten runs of five invented questions on the engine's own machine, with the same model and a warm server, medians:

| | Before | After |
|---|---|---|
| Seconds to the first words | 20 | 6 |
| Seconds to the answer | 41 | 13 |
| Seconds to the follow-up questions | 44 | 17 |
| Words in the answer | 218 | 86 |

These runs had an empty library. With a real one, most of the time went into the look through what the person keeps, before the web:
a question that nothing there has any part of now goes on after the first look.

The answers are shorter and say less. The server was busy with another model in some runs, and those runs are slower in both columns.
