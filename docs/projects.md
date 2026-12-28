# Projects

A project is a place to work on one thing: its files, recordings and ideas, the person's instructions, and the sessions
held in it.

| Part | Where | When the project is deleted |
|---|---|---|
| Name, description, pin, archive | `projects` | goes |
| Instructions, up to 8,000 characters | `projects.instructions` | go |
| Context: files, folders, links | `project_sources`, one file can be in several projects | the files stay |
| Context: recordings and ideas | `project_id` on the recording and the idea | they stay |
| Reminders set in it | `reminders.project_id` | they stay |

Archiving takes a project out of the list and changes nothing in it.

A file is read by the engine from its own disk, as every source is. Adding one that VoxScribe has already does not add it
twice. Taking something out of a project deletes nothing.

**Reminders.** `POST /v1/projects/{id}/reminders` sets an ordinary reminder: it is told once, at its time, like one that
was set by voice. A question that asks itself every week does not exist yet, and no route pretends that it does.
