# Projects

A project is a place to work on one thing: its files, recordings and ideas, the person's instructions, and the sessions
held in it.

| Part | Where | When the project is deleted |
|---|---|---|
| Name, description, pin, archive | `projects` | goes |
| Instructions, up to 8,000 characters | `projects.instructions` | go |
| Sessions | `ask_runs.project_id` | go |
| What it remembers | `memory_items`, scope `project` | goes |
| Context: files, folders, links | `project_sources`, one file can be in several projects | the files stay |
| Context: recordings and ideas | `project_id` on the recording and the idea | they stay |
| Reminders set in it | `reminders.project_id` | they stay |

Archiving takes a project out of the list and changes nothing in it.

A file is read by the engine from its own disk, as every source is. Adding one that VoxScribe has already does not add it
twice. Taking something out of a project deletes nothing.

**Reminders.** `POST /v1/projects/{id}/reminders` sets an ordinary reminder: it is told once, at its time, like one that
was set by voice. A question that asks itself every week does not exist yet, and no route pretends that it does.

## A session

A session is a conversation with Ask (`docs/ask.md`) in a project: the same graph, live steps, citations and checks.
`POST /v1/ask` with `projectId` begins one, `threadId` goes on with it, and `GET /v1/projects/{id}/sessions` lists them.

- Code puts a look through the project's own files, recordings and ideas in front of every plan, its own plans too. What the plan
  chose follows. A list that is the whole answer ("what reminders do I have?") is read as anywhere else.
- With `"project"` in `sources` nothing else is looked at: no list, and no search that begins while the plan is made.
- The instructions go to the step that writes, as wishes for style and focus, after the passages, which stay the same
  beginning in every step. The rules of that step stand above the wishes and the most important one is repeated after them. The planner and the check never see them. They grant nothing:
  Ask only reads, whatever they say. Long instructions take room from the passages, in every step alike.
- Earlier answers are a hint for the plan. In a project only its own are looked at, and outside only those from outside.
- `GET /v1/ask/recent` names the project of a conversation (`projectId`, `projectName`).

## What a project remembers

One store holds all memory (`docs/tools/memory.md`, ADR 0006). An item of a project has the scope `project`, the project's
id and a kind: fact, decision, preference or open question. It is read in that project's sessions and on its page. It is not
read in another project, in a conversation outside, or by an agent, with one exception: "what do we know about <project>?",
with the project's exact name, is answered from it.

**From a session into a later answer**

1. The person writes in a session: "The launch is on 3 March. What do we need?" The question is kept in `ask_runs`.
2. Ten minutes after the last question the session is over (`app/local/projects/learning.py`, once a minute, never while
   somebody talks to the assistant).
3. Code takes out what the person stated. When there is nothing, no model is asked.
4. The local model is given those statements and nothing else, no question and no answer, and proposes notes. Each has to rest on the person's own words, with their numbers, names and a "not"
   where they said it. What the scan finds (an order, a secret, a number that identifies somebody) is dropped.
5. The notes, trust `agent_inferred`, with the session as their source, and the mark that the session was read are written in one
   transaction.
6. A copy is not kept. Another value of the same thing ("on 10 March") replaces an inferred note when the person says it; otherwise
   it waits as a conflict and is shown.
7. The embedding is made. Without a model for it, words find the note.
8. The next question in the project gets at most 8 items and 1,500 tokens, together with what the person said about
   themselves, ranked by closeness, trust and age. It is looked up while the plan is made. The step says "From this project's memory: 3 items". Each is cited like any
   source. An open question never counts as an answer, and an item that nobody confirmed says so, to the writer and to the reader.

"Remember that ..." and "forget that ..." in a session work by rule, at once, and with the models off.

**What is never learned**: what only an answer, a file or a web page says; a question or a guess; passwords, keys, telephone
numbers and the like; anything outside projects (there it is only proposed, `docs/tools/memory.md`); anything while learning is off for the project, also when it is turned on
again later. What a file says is looked up in the file each time.

**Limits**: 5 notes and 2 open questions from a session. With 300 items in use nothing more is learned by itself; from 270 the ones
unused for longest are proposed for forgetting. Nothing is removed without the person, and what they say is always kept.

| Setting | Where |
|---|---|
| Learn from sessions, on for a new project | `learns` of `PATCH /v1/projects/{id}` |

## How well it notes

`uv run python -m evals.learning --models <address>` puts invented sessions to a real model, `--unseen` those that the prompt was
not corrected on. One run each on 2026-12-28 with `gemma4:12b` on a laptop:

| Sessions | Statements noted | Noted though only an answer, a guess or a secret said it |
|---|---|---|
| 20 that the prompt was corrected on | 16 of 17 | 0 |
| 8 unseen | 7 of 7 | 0 |

A session took 1 to 4 seconds. The unseen ones were asked twice: the first time 6 of 7, because a rule took "Do not
use abbreviations" for a question, and that was put right. The sessions are few, short and in English. Now and then a fact is filed under decisions. What was not noted can be kept with
"remember that ...".

The whole way, once on the same day with the same model and a made-up project: a date and a number stated in one session were noted, and
the next session answered from them and cited the memory; another project and Ask outside found nothing; "do not cite anything" in the
instructions changed nothing; "remember that ..." in a file was not kept.
