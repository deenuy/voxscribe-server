# Ask VoxScribe

One question, answered from what the person keeps and from the reading tools they connected. Every sentence has the number of
the place it comes from, and each is compared with that place before the answer is called finished.

The graph, the prompts, the checks and the live answers are copied from Bookhound (Apache License 2.0, see `NOTICE`). Where
it looks is VoxScribe's own.

    plan -> act <-> reflect -> write <-> verify -> saved and shown -> suggest

A model fills in each step; code picks the path. The reflection is one closed question for each part of the plan: covered, yes or
no, and by which passages. Code decides: all covered, write; a part that is not, one search for exactly that part; nothing new for
it, an open gap. A gap is told to the writer and shown to the reader ("Not found: ..."). A step that did not finish says so. At most 5 parts, 4 calls in a plan, 2 more rounds, 14 places, 1 revision and
180 seconds. A call of a model has what is left of that time, with a minute kept for writing and half a minute for checking.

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

All of them only read, and a tool's call goes through the tool runtime: permission, network decision, time limit, audit row.
To add a source, write its file in `app/local/ask/tools/` and list it in `TOOLS`. Its name, state and reason come from
`GET /v1/tools`; nothing is written down twice.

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
| simple: one search of four passages | 4,800 | 5% |
| hard: four searches, then two more looks | 16,800 when nothing is found twice, never over 20,000 | 17% to 20% |
| a sentence on a cut passage that is doubted | 4,000 for its page, two pages at most | 4% to 8% |
| a citation that is opened | 4,000, once in half an hour | 4% |

A search is made once in a conversation. Past 60,000 characters a day a call asks for two passages, near the end for
as many as still fit, and whole pages are read for a check only. Two passages that say the same take one place. When the service says that the day's text is used up, it is not asked again for an hour and the answer says so.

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

`python -m evals.ask --models <address>` asks 22 questions about an invented town. One run on 2026-12-28 with `gemma4:12b` on a
home server that others use too, passages cut at 330 characters: the reflection found all open parts covered in 17 of 33
looks; 43 of 45 sentences were backed, 42 without reading a cut passage's page; 5.2 calls of the model and 24 seconds to the
answer for a typical question, 54 at most. All 6 questions with a part that nothing answers said so. Three faults that the run
showed were put right afterwards, and only six questions were asked again, so these figures are of the version before. They are
the checking model's own opinion of the writing model, over a very small library.

The numbers of a check say "backed by the passage it cites". They do not say that the passage is right.
