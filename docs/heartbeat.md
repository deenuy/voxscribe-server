# The heartbeat

The engine is a process that stays up, with one loop that wakes when something is due. This page says how others can see that the
loop is alive, and how the work it does by itself outlives a restart.

## The parts

| Part | File | What it does |
|---|---|---|
| The loop | `app/local/voice/due_scheduler.py` | Sleeps until the next due time, at most a minute, or until a row changes. Fires what is due |
| The beat | `app/local/heartbeat/beat.py` | Each pass that ended, what was fired, what failed. In memory for `/health`, and in `engine_heartbeat` and `engine_log` |
| Work that comes round | `app/local/heartbeat/periodic.py` | One row for each job in `periodic_jobs`: next time, lease, tries, and what becomes of a missed time |
| Its rows | `app/local/heartbeat/rows.py` | One connection of its own, on the engine's schema. The pool is for a person's data, in that person's scope |
| Which work | `app/local/heartbeat/service.py` | The list of jobs, and opening everyone's data before the first pass |
| Asked from outside | `app/local/routers/heartbeat.py` | `GET /health` and `GET /v1/heartbeat` |

## The jobs

| Job | When | A time missed while the engine was off |
|---|---|---|
| `memory_upkeep` | each hour | done once. The facts from the day's episodes are drawn by the first round after 3:00, however late that is |
| `retention` | 4:20 | done once |
| `project_learning` | each minute, when nobody speaks | left out: the next look finds the same |
| `memory_jobs` | each 20 seconds, when nobody speaks | left out. The work itself has rows of its own |
| `feeds` | a look each quarter of an hour | done once. Each feed knows when it was last brought |
| `staff_watch` | each minute, with `VOXSCRIBE_STAFF_BOARD` | left out: the next look finds the same (docs/staff-board.md) |

The jobs that only look write a line in the log when they found something to do. Every other firing has its line:
`heartbeat: fired job=<name>`.

What a person sets keeps its own rows and is asked by the same loop: reminders and timers, the brief (its day, with a lease and
three tries), check-ins, routines and watches.

A job that fails is tried again after one minute, then two, four and so on, at most half an hour. After five tries a daily job
waits for its next day. It keeps no other job waiting.

## Health

`GET /health` needs no token and asks nothing else, so it answers in a moment. It is 200 while a pass of the loop ended in the last
three minutes, and 503 otherwise. A pass that fails does not count. `/v1/health` carries the same as `heartbeat`, and is `degraded`.

A watchdog outside the engine asks this each minute. It says why it starts the engine again in `VOXSCRIBE_START_REASON`
(`watchdog` or `restart`). A start without a reason, after an engine that did not end properly, is noted as `crash`.

## To add a job

One line in `jobs_of()` in `service.py`: a name, the work, `every_s` or `at`, whether a missed time is done once or left out, and the
longest it may take. The work raises when it failed.
