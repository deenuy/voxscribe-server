# voxscribe-server

The local voice assistant engine for VoxScribe products. Runs on-device, never sends audio to the cloud.

Say **"hey vox"** and the assistant wakes, listens, replies by voice, and goes back to standby -- all from one local process, one PostgreSQL database.

## What it does

- **Wakes on "hey vox"** -- a two-stage gate (keyword detector + Silero VAD + Whisper confirm) so random speech, background noise, and other wake phrases never open a session.
- **Understands natural speech** -- Whisper ASR, turn detection with pause-band patience, barge-in during replies.
- **Replies by voice** -- Kokoro TTS with clause-level streaming (second clause starts synthesizing while the first plays).
- **Never speaks uninvited** -- every spoken output passes a speech guard; chime transcripts, sub-500ms turns, and low-ASR-confidence audio are discarded silently.
- **Background tasks** -- searches and long lookups run in a delegate lane while the assistant keeps answering simpler follow-ups.
- **Reminders and timers** -- "remind me tomorrow at 8 pm to call the dentist" is read back in words and saved only on a yes; "set a timer for ten minutes" starts at once and can be cancelled by voice. Rows live in the tenant's schema; a confirmation is spoken only with its receipt.
- **Spoken controls** -- pacing, volume, hold, repeat, shorter/longer by voice.
- **Session memory** -- names and preferences extracted from each turn, injected into the next reply.
- **Runtime-mutable profile** -- name, wake phrase, voice, speed, and system prompt change at runtime with no restart.
- **Echo cancellation** -- WebRTC AEC3 so the assistant does not hear its own replies through the mic.

## Architecture

A ports-and-adapters voice host (`app/local/voice/host.py`) wires ten typed session ports to swappable adapters. The host runs a five-stage cascade:

```
Capture → Recognize → Turn → Reply → Playback
```

No audio library, database driver, or platform call appears above the port boundary. Swap any adapter without touching the cascade logic.

```
Microphone
    │
    ▼
 PortAudioCapture  (pyaudio ring buffer, AEC reference signal)
    │  raw PCM frames
    ▼
 WhisperRecognize  (faster-whisper, finalize timeout, partial fallback)
    │  TranscriptChunk
    ▼
 TurnDetector      (pause bands, speech guard, silent close, barge-in)
    │  TurnResult
    ▼
 OllamaReply       (spoken controls, delegation routing, memory injection)
    │  reply text
    ▼
 KokoroPlayback    (clause streaming, end cue off hot path, echo guard)
```

## Quick start

```bash
# Install (Python 3.13 recommended, 3.10+ supported)
uv sync --extra wake --extra dev

# Fetch the wake detector model (once)
uv run tools/fetch_wake_models.py

# Start the engine with the voice assistant
uv run --extra wake python -m app.local.engine --wake

# Development (no auth, debug trigger enabled)
uv run --extra wake python -m app.local.engine --wake --no-auth --debug-trigger
```

The engine listens on a free port (printed at startup). Connect ideascribe-app to it via `VOXSCRIBE_ENGINE_URL` in the app's `.env`.

## Running with Docker

```bash
make build      # build the container image
make up         # build and start in the background
make health     # GET /v1/health (from outside the container: see note)
make down       # stop and remove
```

The engine binds to `127.0.0.1` (loopback) inside the container by design, so the port
exposed by Docker (`8000:8000`) is not reachable from the host or from other containers.
The `HEALTHCHECK` runs from inside the container and succeeds. External bind address and
authentication are owned by task PL08/PL27. `VOXSCRIBE_DATABASE_URL` must be set via
`env_file` or `-e` before the engine will start.

## Running with the app

```bash
cd ../ideascribe-app
make start          # starts PostgreSQL, API, engine and app together
make health         # checks all components can reach each other
make logs           # follows all logs
make stop
```

## The voice client: the engine on another machine

When the engine runs on another machine, `voxscribe-voice-client` hears and speaks on this one. It is
the same voice host with ports that need no database: the microphone, the wake phrase, the recognizer
and the Caramel voice are here, and every reply comes from the engine as text. Audio never leaves this
machine, and nothing is said that the engine did not send, except one fixed line when the engine
cannot be reached. The desktop app starts it, watches it and stops it.

```bash
uv sync --extra all --extra caramel       # and the Caramel weights, see "Choose the voice"
export VOXSCRIBE_ENGINE_URL=https://...   # https, or http on a loopback address only
read -rs VOXSCRIBE_ENGINE_TOKEN && export VOXSCRIBE_ENGINE_TOKEN   # never an argument
.venv/bin/voxscribe-voice-client          # then type {"id": 1, "cmd": "arm"}; Ctrl-D ends it
```

It starts with the microphone closed and opens it when it is told to arm. Its state is one line of JSON
on stdout: `starting`, `off`, `ready`, `listening`, `no_microphone`, `no_speaker`, `no_sound`,
`engine_unreachable`, `engine_refused`, `no_voice` or `failed`. When the Caramel voice cannot load it
does not listen: there is no second voice. `app/local/voice_client/main.py` has the whole protocol.

The voice settings below apply to it, with two defaults of its own: a turn ends after a pause of 0.9
seconds, and `~/.voxscribe/caramel/voices` is used for added voices when it exists.

`tools/voice_bench/client_replay.py` replays recorded callers through the whole client, with no
microphone and no speaker, and reports the time from the end of speech to the first sound.

## Key configuration

```bash
# Wake detector: open-vocabulary keyword spotter (default) or trained OWW model
VOXSCRIBE_WAKE_DETECTOR=openvocab     # or: oww
VOXSCRIBE_WAKE_PHRASE="hey vox"       # phrase for the open-vocabulary detector

# Two-stage gate thresholds
VOXSCRIBE_WAKE_PATIENCE=2             # consecutive frames required
VOXSCRIBE_WAKE_VAD_THRESHOLD=0.3      # Silero speech ratio in 1s pre-roll
VOXSCRIBE_WAKE_CONFIRM_DURATION_S=2.0 # Whisper confirm window

# Echo cancellation (requires pywebrtc-audio)
VOXSCRIBE_AEC_ENABLED=true            # false to disable WebRTC AEC3 (default: true)
VOXSCRIBE_NOISE_SUPPRESS_ENABLED=false # noise suppression (raises WER on fan fixture)

# Finalize timing
FINALIZE_TIMEOUT_MS=2000              # max wait for Whisper final pass

# Barge-in (only active when AEC is on)
BARGE_IN_ENERGY_THRESHOLD=0.03
BARGE_IN_MIN_FRAMES=4                 # 160ms

# Background delegation
STALE_RESULT_S=300                    # how long a delegate result stays fresh
THINKER_TIMEOUT_S=30                  # max time for a background thinker

# Reminders and timers (PL46)
VOXSCRIBE_REMINDER_MISSED_WINDOW_S=43200   # what came due while the engine was off is said once at
                                           # the next start if at most this old; older is only listed
VOX_TIMEZONE=America/Toronto               # the device's zone for spoken times; unset: the OS zone

# How the assistant talks (app/local/voice/expression.py holds every line it says on its own)
VOXSCRIBE_VOICE_EXPRESSIVENESS=natural    # plain | natural; unset: natural for personal and
                                          # IdeaScribe, plain for senior care and classroom
VOXSCRIBE_VOICE_THINKING_AFTER_S=1.5      # natural: one thinking line if a reply is this late
VOXSCRIBE_VOICE_KEEP_WARM_S=60            # while waiting: keep the models loaded this often (0 = off)
VOXSCRIBE_VOICE_NO_SPEECH_LIMIT_S=120     # a session with no recognised speech ends after this

# Voice (see "Choose the voice" below)
VOXSCRIBE_VOICE_PROVIDER=kokoro           # kokoro | caramel
VOXSCRIBE_CARAMEL_WEIGHTS_DIR=            # unset: ~/.voxscribe/caramel/<revision>/
VOXSCRIBE_CARAMEL_VOICE=caramel-2-female  # or caramel-2-male, or an added voice's name
VOXSCRIBE_CARAMEL_VOICES_DIR=             # a folder of added voice profiles; unset: none
VOXSCRIBE_CARAMEL_MEMORY_LIMIT_GB=6       # GPU memory the Caramel engine may use
VOXSCRIBE_CARAMEL_WIRED_GB=0              # so much of the model stays in memory for good; 0 leaves it to macOS

# The voice client's engine (voxscribe-voice-client only)
VOXSCRIBE_ENGINE_URL=                     # https, or http on loopback
VOXSCRIBE_ENGINE_TOKEN=

# Clause streaming
MIN_CLAUSE_WORDS=4
MAX_CLAUSE_WORDS=25

# Tools that run as separate programs (needs the `connectors` extra). Unset: that connector is off
VOXSCRIBE_BOOKHOUND_URL=                  # Bookhound's own connector; unset: http://127.0.0.1:8600/mcp
VOXSCRIBE_WEATHER_PROVIDER=               # open-meteo (no key; non-commercial use; show its name)

# Background runs (needs the `agents` extra, personal product only; the person turns them on)
VOXSCRIBE_RUN_MAX_TOKENS=60000            # what one run may read and write, at most 200000
VOXSCRIBE_RUN_MAX_SECONDS=120             # also _MODEL_CALLS=12 _TOOL_CALLS=8 _HANDOFFS=6 and others:
                                          # app/local/agents/budgets.py lists them with their maximums

# What the AI models were used for (docs/usage.md)
VOXSCRIBE_USAGE_RATES_FILE=               # your prices for models outside this machine; unset: none is known
VOXSCRIBE_USAGE_RETENTION_DAYS=90         # single calls; the sums of their days stay longer

# Quiet hours (comma-separated HH:MM ranges, engine timezone)
VOXSCRIBE_QUIET_HOURS="22:00-07:00"

# Auth
VOXSCRIBE_NO_AUTH=false               # true in development to skip JWT
VOXSCRIBE_DEBUG_TRIGGER=false         # true to allow POST /v1/wake/trigger
```

Full reference: `app/local/config.py` (server-level) and `voxscribe/profile/schema.py` (assistant profile).

### Choose the voice

Kokoro is the default voice. Caramel-2 runs on Apple Silicon only and needs the `caramel` extra and
its weights, which are not in any wheel and are provisioned once per machine:

```bash
uv sync --extra all --extra caramel
uv run python -m voxscribe.tts.caramel.provision                 # downloads and checks the weights
uv run python -m voxscribe.tts.caramel.provision --from <folder> # or copies them from a folder
```

Then set `VOXSCRIBE_VOICE_PROVIDER=caramel` in the environment or the `.env` and start the engine
as usual. The weights land in `~/.voxscribe/caramel/<revision>/` unless `VOXSCRIBE_CARAMEL_WEIGHTS_DIR`
points elsewhere. They are checked against their checksums when the engine starts. Without the
extra or the weights, or when they do not match, the engine speaks with Kokoro, and
`GET /v1/health` says so under `providers.tts`: `name` is the voice speaking, `requested` the one
asked for, and `reason` why they differ.

### Add a Caramel voice

A Caramel voice is a small data file, not a model. The release has two. To add one, put its
profile in a folder with a `voices.json` that lists it, and name the folder:

```json
{"voices": {"my-voice": {"file": "my-voice.safetensors", "sha256": "<sha256 of the file>", "kind": "designed"}}}
```

```
VOXSCRIBE_CARAMEL_VOICES_DIR=~/.voxscribe/caramel/voices
VOXSCRIBE_CARAMEL_VOICE=my-voice          # optional: make it the default voice
```

An added voice appears in `GET /v1/assistant/voices` after the release's voices and can be stored
like them. A profile is used only when it is listed, its checksum matches and its tensors have a
voice profile's layout; any other is refused by name, the release's voices still speak, and when
the refused voice was the default, health gives the reason. The only kind accepted is `designed`:
a voice made from the model's own output with no recording of a person. A cloned voice, or one
made to resemble a real person, is not accepted. The manifest is your statement of how the
profile was made; the engine cannot tell this from the file.

A voice made from a quiet reference speaks quietly, and a clause that falls under the loudness
step's floor is played as it came, which can be too low to hear. Give such a voice a fixed gain in
its entry: `"gain_db": 18` (a number from 0 to 30). The gain is applied to that voice's audio
after the model and before the loudness step, so it changes no word the voice says. Pick the
figure that brings the voice's speech level to that of the release's voices.

### Check that a voice says what it was given

Numbers, prices, dates, times and phone numbers are written out as words before a voice speaks
them. To check a voice against the test clauses for each product:

```bash
uv run python -m app.local.voice.fidelity --provider kokoro --provider caramel --clips ./fidelity-clips
```

Each clause is spoken by the real voice and heard back by the engine's recognizer. The report lists
every clause where a number, date, time or dose word came back changed, dropped or added, and the
command exits with status 1 when there is one. A count cannot tell a voice's mistake from the
recognizer's, so `--clips` saves those clauses as audio, with a `listen.txt` of what was given and
what was heard. A flagged clause is heard a second time with digits allowed and both hearings are
shown; the second never clears a clause. `--step off` gives the voice the text as written, to see
what writing numbers out changes. This loads the speech models and takes a few minutes for each
voice.

### Hear the assistant's lines

```bash
uv run python -m app.local.voice.audition --out ./audition --play
```

Renders every reaction, thinking line and farewell with the configured voice (Kokoro; `--voice`
and `--speed` to choose), writes each as `<list>-<name>.wav` under `--out`, prints them by name and,
with `--play`, plays them in turn. To strike one, delete its name from its list in
`app/local/voice/expression.py`: it is gone from the assistant and from the audition.

### Read a script aloud

For a talk or a demo that is prepared beforehand. The script goes in as text, and sound files come back:

```bash
echo '{"steps": ["First, we open the page.", "Then we ask a question."], "say": {"evals": "ee-vals"}}' \
  | uv run python -m app.local.voice.read_aloud --wpm 165 | tar -xf - -C ./sound
```

Each step becomes `step-01.wav` with its text beside it, all in one Kokoro voice at one speed. The text is written into no log and no
file of the engine. When something fails there is no sound at all, one line says why, and the exit status is not 0
(`app/local/voice/read_aloud.py` lists them). It is a program of its own: the engine does not have to run, and is not touched.

## API

### Voice assistant

```
GET  /v1/assistant/profile          read the current assistant profile
PATCH /v1/assistant/profile         update name, wake phrase, voice, speed, system prompt, end phrases
POST /v1/assistant/profile/reset    reset to defaults
GET  /v1/assistant/voices           list available TTS voice IDs

GET  /v1/wake/state                 current engine state (armed / session / hold / …)
POST /v1/wake/power                 notify of system sleep/wake events
POST /v1/wake/trigger               open a debug session (requires --debug-trigger)
```

### Meetings / scribes

```
POST /v1/meetings                   create a meeting record
POST /v1/meetings/{id}/start        begin recording a meeting (voice session)
POST /v1/meetings/{id}/stop         end a meeting recording
GET  /v1/meetings                   list meetings
GET  /v1/meetings/{id}              one meeting with transcript, summary, tasks
PATCH /v1/meetings/{id}             edit title, notes, project
POST /v1/meetings/{id}/edits        atomic edit commit (transcript + summary + tasks)
DELETE /v1/meetings/{id}            delete a meeting
POST /v1/meetings/import            import audio, text, or YouTube URL
```

### Live transcription

```
WS  /v1/meetings/{id}/live          WebSocket; streams ASR chunks and voice events
GET /v1/health                      engine status, model states, speech activity
```

### Connector secrets

```
GET    /v1/connectors                         connectors, their states, whether a secret can be stored
PUT    /v1/connectors/{connector_id}/secret   store or replace a connector's secret
DELETE /v1/connectors/{connector_id}/secret   delete it
```

A secret is encrypted in the database with a key kept in the macOS login keychain of the user that runs the
engine (`VOXSCRIBE_KEYCHAIN_PATH` names another keychain file). No route returns a secret. Nothing can be stored
when the keychain is locked or missing, or when the engine runs with `--no-auth`; the list says why. A lost key
cannot be replaced: every stored secret then has to be entered again.

### Control plane: agents, runs, approvals, memory

```
GET    /v1/agents                          the agents, their state, tools and counts; whether runs are on
PUT    /v1/agents/enabled                  turn background runs on or off (off by default)
POST   /v1/agents/{name}/pause             also /resume and /stop; stop cancels the agent's open runs
PUT    /v1/agents/{name}/tools/{tool}      withdraw a tool from an agent, or give it back

GET    /v1/runs                            runs, newest first (state, limit, cursor)
POST   /v1/runs                            queue a run for a typed request (202); three may wait
GET    /v1/runs/{id}                       one run; /journal what it did, /result its gated sentences
POST   /v1/runs/{id}/cancel                cancel an open run

GET    /v1/approvals                       proposals (state)
POST   /v1/approvals/{id}/approve          yes, to the arguments named by argsDigest; also /decline

GET    /v1/memory                          what the agents remember (scope, type, trust, q, state, cursor)
POST   /v1/memory                          the person adds something in their own words
GET    /v1/memory/known                    what is known about the person, under headings; /known/text gives it as a text file
PUT    /v1/memory/learning                 may Vox propose what to keep from what is typed in Ask; off until turned on
GET    /v1/memory/uses?sessionId=          what each answer of a conversation used of memory, and what was kept in it
PATCH  /v1/memory/{id}                     correct an item: a new version, marked the owner's
POST   /v1/memory/{id}/confirm             accept a quarantined, untrusted or contradicting item
DELETE /v1/memory/{id}                     forget an item and every version of it
GET    /v1/memory/export                   items, grants and memory events as JSON (person)
GET    /v1/memory/grants                   who may read whose items; DELETE /v1/memory/grants/{id} revokes

GET    /v1/dashboard                       figures over stored rows for 24h, 7d or 30d, and health
GET    /v1/me                              the person's name, location, picture and how much is kept for them
PATCH  /v1/me                              change some of it; PUT and DELETE /v1/me/picture for the picture
GET    /v1/traces                          the newest turns, runs and jobs, without a word of them
GET    /v1/traces/{id}                     every step of one, with its time (docs/traces.md)
GET    /v1/traces/status                   how many trace records are stored, and how many were lost
GET    /v1/usage                           what the AI models were used for: tokens, time, cost (docs/usage.md)
GET    /v1/usage/calls                     the newest calls of a model; /v1/usage/export the same as CSV
GET    /v1/usage/limits                    your own limits on it; PUT replaces them
```

Agents, runs and approvals exist in the personal product only (403 `mode_not_allowed` elsewhere). A request, a
result, an argument and a remembered word are returned to the person they belong to and are in no log, event or
journal record. `GET /v1/runs/{id}/result` is the delivery: the first answer marks the run delivered, and every
later one says `alreadyDelivered`, so a client that speaks says a result once.

### Background runs

A request that takes several steps runs beside the conversation. To turn them on:

```bash
uv sync --extra all --extra agents            # LangGraph, used for the order of steps and nothing else
curl -X PUT  $ENGINE/v1/agents/enabled -H "$AUTH" -H 'content-type: application/json' -d '{"enabled": true}'
curl -X POST $ENGINE/v1/runs -H "$AUTH" -H 'content-type: application/json' \
     -d '{"request": "work out 18 percent of 240 and split it three ways"}'
curl $ENGINE/v1/runs/<id>/journal -H "$AUTH"  # what it did, step by step
curl $ENGINE/v1/runs/<id>/result  -H "$AUTH"  # "That's 43.2." "Split 3 ways, that's 14.4."
```

What a run may do is decided by rules, not by a model:

- **Which tool.** Rules choose the tools for a sum in steps, a search of the person's library and a web
  search. A model chooses one only while `eval_results` holds a pass for exactly this role, model,
  instructions version and set of tool records; without it the run says that it cannot do that yet.
- **What it may touch.** The tools a run may use follow from the words of the request, before anything is
  read. Text from a page, a mail, an event or a book is marked as data and can add no tool.
- **Changes.** A change is stored as a proposal and waits for `POST /v1/approvals/{id}/approve`. The tool
  runtime runs it only with that unused approval, for the same tool, record version and arguments, once.
  By voice: "what's waiting for me?" reads the newest one out, and a yes in the next turn, to a read-back that
  was heard to its end, approves exactly what was read.
- **Limits.** Steps, tokens and time are bounded. One run at a time for each tenant, three waiting. No model
  call starts while a spoken reply is being made. After a restart a run goes on from its last saved step.

When a role's model is not installed, `GET /v1/agents` says `available: false` and names the model and the roles.

`uv run python -m app.local.agents.verify --all` checks every journal against the audit rows, the approvals
and the gate records, offline, and ends with an error when one does not hold.

Errors return `{ error, detail }` with correct HTTP status. The database name, internal paths, and stack traces are never included.

### Running it as a service

Status, deploy, rollback, switches, backup and common problems: [docs/RUNBOOK.md](docs/RUNBOOK.md)

### Tools

- `GET /v1/tools` lists what the assistant can use, with states and actions
- How each tool works, and how to add one: [docs/tools](docs/tools/README.md)

## Database

PostgreSQL 16. The engine manages its own schema via numbered migration scripts.

```bash
make db-migrate    # apply all pending migrations
make db-shell      # psql into the development database
```

Migrations: numbered files in `app/local/migrations/`, one number each, no gaps. See `CHANGELOG.md` for which sprint introduced each.

### Migrations only add: expand now, contract later

Decision (PL32, 2026-11-18). A migration only adds: tables, columns, indexes, views, triggers, rows. Removing or
renaming anything the previous release reads or writes happens in a later migration, shipped in a later release,
once no supported version of the code uses it (the contract step).

Why: the schema outlives the code that wrote it. A person who reinstalls the previous version, a second engine
instance still on older code, and a feature branch run against a shared database all meet a schema migrated by newer
code, and each must keep working. Migrations run automatically against whatever database an engine is pointed at, so
there is no moment at which a breaking change could be coordinated by hand. On 2026-11-18 a test booted an engine on
the developer's database and applied an unmerged migration that dropped `gate_decisions`, a table the running, older
engine still wrote to.

How it is enforced: `tests/test_migration_files.py` fails on `DROP TABLE`, `DROP COLUMN`, `DROP VIEW` or `RENAME` in a
migration unless the file carries a marker naming the earlier migration that started the contract:

```sql
-- contract: completes 021 (gate_decisions has had no writer since 021's release)
```

The same file checks that numbers are unique and have no gap. The runner (`app/local/migrations.py`) applies every
file whose number is not recorded in that schema's `schema_migrations`, in ascending order, and logs a warning naming
any number it applies after a higher one, so a migration that arrives late from another branch still runs. Two
engines or two requests migrating one schema exclude each other with the advisory lock earlier releases also take.

Open contract steps:

- `gate_decisions` (expanded in 021). Since 021 the engine writes the gate's ledger to `gate_records` and never writes
  `gate_decisions`; the old table keeps its rows with `input_text` cleared, and a trigger clears any text an older
  engine still writes. Per-reply outcomes are read from the view `gate_outcomes`. Contract, in a release after the one
  that ships 021: copy into `gate_records` any `gate_decisions` rows written by older engines after 021 (as 021 copied
  the earlier ones), then drop `gate_decisions` and its trigger function, with the marker above.

Two databases and no other: `voxscribe` holds the live data, `voxscribe_dev` is for development (schema `dev`) and tests (throwaway schemas).

## voxscribe-core dependency

The server depends on `voxscribe-core`, the shared intelligence kernel. The dependency is pinned to an exact version and resolved from a wheel tracked in `wheels/`.

```bash
make core-wheel                        # rebuild from ../voxscribe-core at the current tag
make core-wheel CORE_TAG=v0.5.1        # or a specific tag
make core-dev                          # switch to editable sibling for core development
make core-pinned                       # switch back to the tracked wheel
```

Current pin: `voxscribe-core==0.7.0` (`wheels/voxscribe_core-0.7.0-py3-none-any.whl`).

## Tests

```bash
uv run --extra dev pytest tests/voice/unit/ -q     # unit tests, no mic, no DB
uv run --extra dev pytest tests/ -q                # full suite
uv run --extra dev ruff check app/                 # lint
```

No test touches a real microphone or the network, and no test touches the engine's database: tests use their own
database (`VOXSCRIBE_TEST_DATABASE_URL`, default `voxscribe_dev`), created once with `make test-db`, and refuse to
run when it is the engine's database. See `tests/README.md`.

## Project structure

```
app/
  local/
    engine.py              CLI entry point (--wake, --no-auth, --debug-trigger)
    app.py                 FastAPI application factory
    agents/                Background runs: roles, lane, steps (team.py), graph.py (the only LangGraph
                           import), approvals, journal, delivery (store.py is the only reader and writer)
    memory_store/          Shared memory of the agents: scope, trust, grants, versions
    voice/
      host.py              Five-stage cascade, ten session ports
      barge_in.py          Barge-in detector, HeardReply, interruption_note
      clause_splitter.py   Clause-level TTS streaming
      controls.py          Spoken controls (ControlIntent, speed, volume)
      delegate_lane.py     Background delegation (DelegateLane, TaskStatus)
      memory.py            Session memory (MemoryStore, 7 extraction patterns)
      reminder_store.py    Reminders and timers
      profile_store.py     AssistantProfileStore (thread-safe)
    voice_client/          The voice host on a machine without the engine (see above)
    routers/
      assistant.py         GET/PATCH /v1/assistant/profile, GET /v1/assistant/voices
      wake.py              GET /v1/wake/state, POST /v1/wake/power, POST /v1/wake/trigger
      meetings.py          /v1/meetings/*
      live.py              WebSocket /v1/live
    migrations/            numbered SQL migrations (expand only; see Database)
tools/
  fetch_wake_models.py     Download keyword spotter and OWW models (run once)
  train_wake_model.py      Train a custom OWW model on synthetic clips
  wake_synth_clips.py      Synthesize "hey vox" training clips
  voice_bench/             Latency and WER benchmarking harness
tests/
  voice/unit/              301 unit tests (no hardware)
  voice/room/              ROOM-level hardware verification scenarios (25 owed)
wheels/                    Tracked voxscribe-core wheel
results/archive/           Sprint evaluation artifacts
tools/archive/             Pre-sprint tool scripts
```

## Changelog

See `CHANGELOG.md`. Current version: **0.12.0** (companion personality, speaking signal and self-hearing fixes).
