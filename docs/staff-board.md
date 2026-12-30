# The AI staff board

Who works for the person, on what, and what needs them, led by Vox as Chief of AI Staff. Personal product only. Off in code
(`VOXSCRIBE_STAFF_BOARD`). Code: `app/local/staff/`. Routes: `app/local/routers/staff.py`.

## Two things

- A **member of the staff** does the work: Vox, or an agent of the person (`personal_agents`).
- A **piece of work** (assignment) is owned by one of them, and is active from the moment it is accepted until it closes, also while it
  sleeps. Waiting is a row with something that wakes it.

The specialists of a background run (`app/local/agents/roles.py`) are neither: they do the steps of a run for Vox. The board names them in
`behind`, so that five of them beside seven agents puzzles nobody.

## Where each row comes from

| Kind of id | Type | From | Can be |
|---|---|---|---|
| `vox:chief` | always_on | its own row, one for each person | nothing: it never closes |
| `routine:` | scheduled | `routines`, `routine_runs` | paused, resumed, cancelled; run now when it researches |
| `watch:` | watch | `responsibilities` | paused, resumed, given more time, cancelled |
| `brief:day` | scheduled | the settings of the brief, once it was on | paused, resumed |
| `checkin:all` | standing | the settings of the check-ins | paused, resumed |
| `calendar:ahead` | standing | the look ahead, while a calendar can be read | nothing here |
| `work:` | mission | `works` | given more time, cancelled |
| `run:` | one_off | `agent_runs`, with its `proposals` | cancelled; its approval is given at `/v1/approvals` |
| `system:` | system | `periodic_jobs` and the backup's files | nothing here |

These tables stay the truth: the board reads them each time and keeps no copy. `assignments` (migration 080) holds only what has no home
there: the chief's post, the end of long work, and work that was cancelled and whose own row is gone with it.

A feature comes onto the board with a small class, `source.Source`, and one call of `source.register`. `source.py` shows both.

## Rules

- `states.check` says which change is allowed. `store.move` is the one place that changes a state here, and it writes the event in the same
  transaction. A time that failed never closes work that comes back.
- A watch and a mission have an end. A watch without one gets 30 days, and that is read back before the yes. Long work gets 14.
- A run that is kept here (`assignment_runs`) says that it lives (`beat`). After five quiet minutes it is tried again, after three tries it
  has failed. The other features keep their own leases.
- Vox as the chief is code: `chief.look`, once a minute as the job `staff_watch`, ends what is over and tells the screens when the board
  changed. No model is asked, nobody is spoken to and no approval is given.
- Health is the heartbeat's: on duty, degraded (a failed pass, a source that cannot be read, a routine whose time passed) or offline.

## Told to the screens and aloud

`staff.changed` on `GET /v1/events` says that the board is another one, at most about once a second. "What is my team working on?" is
answered from the same board by rule (`say.py`), typed and spoken. Only whole sentences are taken.

To keep the times elsewhere one day, a workflow server for example, only `responsibilities/timing.py` (`Timing`) is exchanged. The board
does not know who wakes what.
