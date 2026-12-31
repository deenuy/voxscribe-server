# Career Scout

An agent with one job, a memory of its own and a process of its own: it finds and assesses founding and engineering leadership roles at
startups and helps the person pursue them. Personal product only. Off in code (`VOXSCRIBE_SCOUT_AGENT_ENABLED`; it also needs
`VOXSCRIBE_RESEARCH_ROUTINES`). It sends no application and no mail, and it does not touch the calendar.

Vox orchestrates: it knows that a question about roles is this agent's, hands it over, and tells what came back. It holds no logic of
looking for work, and it never waits for a piece of work.

## The way of one time

```
engine:  due scheduler, or a word to Vox ──> agent_tasks (one row for each time) ·····waits beside the scheduler····· result ──> kept, chat, outbox, one spoken sentence
                                                   │ lease, heartbeat                                                   ▲
worker:                                            └──> load_profile ─ plan ─ discover ─ dedupe ─ fetch_extract ─ rank ─┤
                                                                          ▲                                    broaden ─┘ (too few: twice at most)
                                                                          └────────────────────────────────────── compose ─ verify ─ publish
```

| Part | File |
|---|---|
| The harness: definition, rows and leases, presence, gate, tools, loop | `app/local/harness/` |
| The definition of the agent, with a version | `app/local/ask/scout/spec.yaml` |
| The steps. What they do with a posting is `ask/routines/research.py`, the same as without the agent | `app/local/ask/scout/graph.py` |
| Points, the person's hard rules | `app/local/ask/scout/judge.py` |
| The sentence of the page behind each fact | `app/local/ask/scout/evidence.py` |
| Profile in versions, learning in small steps | `app/local/ask/scout/profile.py`, `learning.py` |
| Handing over, waiting, taking back | `app/local/ask/scout/handover.py` |
| Where Vox passes a question on; the chat with the agent | `app/local/ask/scout/desk.py`, `chat.py` |
| The worker, and its service on macOS | `app/local/worker.py`, `scripts/worker-service.sh` |
| Rows | migrations 082 and 083 |

## What holds

- **One path tells.** The worker writes only its own rows. The engine keeps a result and tells it, with the code that tells a time once whatever happens in between.
- **A stop costs nothing.** The state of the graph is stored after each step, and each posting that was read is stored by itself. A worker that is killed is followed by one that goes on there. A worker that is
  told to stop gives its work back at once.
- **No worker, no loss.** When no worker is there for two minutes, or the one that began is gone for ten, the engine takes the work back in one statement and looks for itself, as before this agent. A worker
  that lost its lease can hand in nothing. An agent that fails three times costs the routine nothing either: the engine looks.
- **People come first.** While somebody talks with Vox or waits for an answer, and for 20 seconds after, no call of a model is begun, and one under way is given up and made again later. The engine says so in one
  row, beside the turns and never in them. That time does not count against the budget.
- **Each fact has its sentence.** Pay, equity, stage, place and visa are copied by rule. A fact for which the page has no sentence is taken back to "not stated".
- **Budgets** of minutes, addresses and calls of a model, from the definition or less when the routine says less. What was found until then is told, as `partial`.

## What it learns

`career_profile` has a version for each change: what the person said and confirmed, what they edited, what was learned, and each way back. Signals (`save`, `skip`, `applied`, `more_like_this`) are kept with how the
find scored. Three that agree about one thing, and none that says the opposite, move its weight by 0.1, between 0.5 and 2. A signal counts for one change. A change of what is ruled out or wanted needs a yes.

What is said in a chat with the agent is not read for what Vox remembers. From the shared profile it reads the lines about work, for the model on this machine, and keeps none.

## What leaves the machine

What a routine that researches sends anyway (docs/routines.md): the search words that the routine shows, the number of a posting to its board, and a request to each page. Of what the agent learned nothing leaves,
with one exception: the public board of a company whose role the person saved is read by that company's name. When the person asks for something else this once, the words of that request are searched for, without
the sentences about themselves and without their name.

## Putting a routine in its care

1. `POST /v1/scout/routines/{id}/shadow`: it looks as if it were the routine's last time that found something. Nobody is told, nothing counts as seen. `GET /v1/scout/tasks/{id}` has the result beside `against`, the number of that time.
2. `PUT /v1/scout/routines/{id}` with `{"owned": true}`: from the next time on it is the agent's, in a conversation of its own. One row is added, and the routine is not changed.
3. Back: `{"owned": false}`, or the switch off. Vox does the routine again, in the conversation from before, with all history and all that was seen.

## The worker

```sh
scripts/worker-service.sh install /path/to/settings    # the settings file of the engine's own service
scripts/worker-service.sh status  /path/to/settings
scripts/worker-service.sh uninstall
```

It opens no port and changes no table. It ends by itself after a release, to be started with the new program, and every five minutes while its switch is off.

## Logs, events and traces

Identifiers, codes, counts and times. The event is `agent.task` {taskId, agent, state, step, at, of}. A trace of a piece of work has the kind `job` and the name `agent.career-scout`.

## What it does not do

The spoken sentences are English. It knows the job boards of `boards.py`. Its rules for a stated preference read short sentences ("no crypto companies"); a longer one is answered with what it looks for now. After a crash the
minutes of its budget begin again, and the addresses do not.
