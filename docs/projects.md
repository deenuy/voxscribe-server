# Projects

A project is a place to work on one thing: its files, recordings and ideas, the person's instructions, and the sessions
held in it.

| Part | Where | When the project is deleted |
|---|---|---|
| Name, description, pin, archive | `projects` | goes |
| Instructions, up to 8,000 characters | `projects.instructions` | go |
| Sessions | `ask_runs.project_id` | go |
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
