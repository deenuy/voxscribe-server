# The record of every conversation

One record for voice and chat. It is written while the conversation goes on, so a crash leaves every finished turn behind. Off until `VOXSCRIBE_CONVERSATION_RECORD=on`, and there is none in senior care and classroom. A few words on the tone of a talk have a switch of their own, `VOXSCRIBE_CONVERSATION_TONE`, which is off as well.

## What is where

Nothing that was said is stored twice. The words stay in the tables that had them, and everything that reads those goes on as before.

| Asked for | Where it is | |
| --- | --- | --- |
| conversations | view `conversations` | over the table `conversation_records` |
| turns | view `conversation_messages` | one row for each message. The words come from `turns`, `replies` and `ask_runs`, the times and the route from the table `turn_records` |
| tool_calls | table `tool_calls` | as it was. View `conversation_tools` has the names that were asked for. A tool of a typed question now names its question |
| egress_log | table `egress_log` | with `allowed_by_rule` |
| memory_changes | view `memory_changes` | over `memory_events`, which gets the turn that caused it, and `memory_uses` |
| agent_events | view `agent_events` | over the runs, the handoffs, the long work and the tasks of the agents |
| system_health | table `system_health` | one row a minute from each computer, and one at once for each change of the network |
| conversation_summary | table `conversation_summary` | the summary of a spoken conversation stays in `summaries.overview` |

A spoken conversation also leaves a line in the chat history (`ask_runs` with a `turn_id`). The record counts it once, as spoken.

Langfuse keeps the steps inside a turn and these tables the facts: `trace_id` links them. It is the id of the turn without its dashes.

## How a conversation ends

`user_closed`, `timeout`, `engine_error` (nothing more came after an answer that failed), `crash` and `engine_stopped` (the engine was gone in the middle, by accident or for an update), `replaced` (too many were open), `unknown`. After a crash the next start of the engine finds out. A typed conversation has no end of its own: half an hour without a question is one, and the next question opens it again. The voice client says when the person pressed End; without its word the engine only sees that nothing more comes.

## The summary

The numbers are written by the database when the conversation ends. Topics, open points and, for a typed conversation, two or three sentences are written by the model on this machine, once nobody has talked or written for two minutes. Three tries, then it stays without words. Only the summary gets a vector, never the transcript. `app/local/record/summary.py find()` searches by it, and no answer uses that yet.

## The computers and the network

Each computer looks at itself every five seconds (`app/local/health/`). A change of the link, the kind of link, the address, the router, the internet, the channel or the sound device is a row at once. It is written to `health.jsonl` on that computer first and goes to the database when it can be reached. The client looks while the voice client runs, which is while the app is open.

No name of a network, no address and no name of a device is kept, but a short digest with a salt that stays on the computer. To see whether the internet answers, a connection to a public address is opened and closed every 15 seconds. It is told nothing.

macOS does not tell a program without the right to the location which access point it uses. The column is empty then, and a move to another one shows as a change of channel.

## How long it is kept

`system_health` 30 days, by the daily sweep. The rest as long as the conversation: deleting a conversation takes its rows along. No sound is recorded. The columns for it exist, and nothing fills them.

## To read it

    python -m app.local.record.story voice <id> --database-url ...

prints one conversation: each turn with its times and who answered, the tools, what left the computer, what changed in memory, the agents, the computers, the summary. It only reads. The page holds the words of the conversation, so it belongs to the person and into no log or repository.

`python -m app.local.record.backfill` does the same record for a conversation of before, from what the older tables kept of it, and only in a copy of the database whose name ends in `_replay`. What was not kept then stays empty.
