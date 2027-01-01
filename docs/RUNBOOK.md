# Runbook: the engine as a service

For the machine that runs the engine all the time ("the server") and the one with the app ("the client"). Commands run on the server unless it
says otherwise; from the client, put `ssh "$SERVER"` before them, with `SERVER=user@host`. `$HOME/voxscribe` holds the settings file, `scripts/`,
`backups/` and the checkout `engine/`. The three `engine-*.sh` scripts come with the app's repository. How the heartbeat works: [heartbeat.md](heartbeat.md).

## Status

In the app: Agents, Monitoring. On the server:

```sh
curl -s http://127.0.0.1:8710/v1/health | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["version"], d["status"], d["database"])'
curl -s http://127.0.0.1:8710/health                              # the heartbeat: ok, and ageS under 60
$HOME/voxscribe/scripts/engine-service.sh status $HOME/voxscribe/.env.server.local
$HOME/voxscribe/scripts/engine-watchdog.sh status                 # loaded, bad looks, restarts, gave up or not
tail -50 $HOME/Library/Logs/voxscribe/engine.log                  # also watchdog.log and backup.log
```

## Restart and deploy

A restart is the last line alone: it backs up first and pauses the watchdog meanwhile. A release, once it is merged to `main` and its checks passed
(`REPO` is the https address of this repository):

```sh
$HOME/voxscribe/scripts/engine-watchdog.sh pause 20
cd $HOME/voxscribe/engine && git fetch "$REPO" main && git merge --no-ff --no-edit FETCH_HEAD
uv sync --extra all --extra caramel --extra connectors --extra agents
$HOME/voxscribe/scripts/engine-service.sh restart $HOME/voxscribe/.env.server.local
```

Then look at Status: the new version, and no ` ERRO` in the log since "engine startup: ready". Never stop or upgrade the shared PostgreSQL.

## Rollback

```sh
$HOME/voxscribe/engine/scripts/rollback.sh --show     # from which version to which. Changes nothing
$HOME/voxscribe/engine/scripts/rollback.sh            # watchdog unloaded, backup, the release before, restart
```

It stops before the engine is touched when the watchdog cannot be unloaded or the backup is not good. No data is lost. Afterwards pause the outside check. To come forward: `git -C $HOME/voxscribe/engine switch -` , deploy, `$HOME/voxscribe/scripts/engine-watchdog.sh install`.
The app, on the client. Each install keeps the one before in `$HOME/.voxscribe/app-backups`:

```sh
osascript -e 'quit app "VoxScribe"'; sleep 10; OLD=$(ls -dt $HOME/.voxscribe/app-backups/VoxScribe-*.app | head -1); echo "$OLD"
mv /Applications/VoxScribe.app $HOME/.voxscribe/app-backups/undone-$(date +%Y%m%d-%H%M%S).app && ditto "$OLD" /Applications/VoxScribe.app && open /Applications/VoxScribe.app
```

## Feature switches

In the settings file, `on` or `off`, then restart. Off keeps the data: `VOXSCRIBE_CHECKINS`, `VOXSCRIBE_MOODS`, `VOXSCRIBE_FEEDS`, `VOXSCRIBE_PLACES`, `VOXSCRIBE_RESEARCH_ROUTINES` ([routines.md](routines.md)), `VOXSCRIBE_SCOUT_AGENT_ENABLED` ([career-scout.md](career-scout.md)), `VOXSCRIBE_STAFF_BOARD` ([staff-board.md](staff-board.md)), `VOXSCRIBE_SHARED_MEMORY`, `VOXSCRIBE_ONE_VOX`, `VOXSCRIBE_EGRESS_LOG` (everything that leaves the machine is written down before it goes, in `egress_log`; while the database takes no row, nothing leaves), `VOXSCRIBE_CONVERSATION_RECORD` (the setup, the turns, the end and the summary of each conversation, and how the computers and their network do: [record.md](record.md)), `VOXSCRIBE_CONVERSATION_TONE` (a few words on the tone of a talk in its summary). Quiet days belong to check-ins and have no switch: press Resume, or take them back, under Personalize Vox, Check-ins. The heartbeat has none.

## Settings

`$HOME/voxscribe/.env.server.local`, readable by its owner only. Edit it with `nano`; never print, copy or commit it. Every name is in `app/local/config.py`. The ones
that matter here: `VOXSCRIBE_DATABASE_URL`, `VOXSCRIBE_SERVER_DIR`, `VOXSCRIBE_ENGINE_PORT`, `VOXSCRIBE_TOKEN`, `VOXSCRIBE_BACKUPS_DIR`, `VOXSCRIBE_LLM_MODEL`,
`VOXSCRIBE_VOICE_REPLY_MODEL`, `VOXSCRIBE_EMBED_MODEL`, `VOX_TIMEZONE`, `VOX_LOCATION`, the switches above, and three that you get yourself:

- `VOXSCRIBE_TMDB_KEY`: themoviedb.org, account settings, API. Either the key or the read access token. Restart afterwards.
- The Google Maps key: in the app, Tools, Google Maps, "Password or key". No restart, and it is kept encrypted. Or `VOXSCRIBE_GOOGLE_MAPS_KEY` here, then restart. In Google Cloud: billing on, the service "Maps Experience agent tools" (`mapstools.googleapis.com`) enabled, and the key restricted to it.
- `VOXSCRIBE_DEADMAN_URL`: healthchecks.io, a new check, period 5 minutes, grace 10 minutes, its ping address. No restart needed.

## Messages to the phone

1. Install the ntfy app on the phone. Make a topic nobody can guess: `echo "vox-$(openssl rand -hex 16)"`, and subscribe to it in the app.
2. In the settings file: `VOXSCRIBE_NTFY_URL=https://ntfy.sh` (or your own server) and `VOXSCRIBE_NTFY_TOPIC=` with the topic; `VOXSCRIBE_NTFY_TOKEN=` only for a server that asks for one. Restart.
3. Try it: set a reminder for five minutes from now and quit the app. To stop: empty the address and restart. What is sent: [phone.md](phone.md). Places: [places.md](places.md).

## Starting without a login

Everything starts when the owner logs in. `$HOME/voxscribe/scripts/engine-daemon.sh` makes the engine, watchdog and backup system services instead:

```sh
$HOME/voxscribe/scripts/engine-daemon.sh check               # what still needs a login here. Changes nothing
$HOME/voxscribe/scripts/engine-daemon.sh prepare             # writes the service files into daemons/, to be read
sudo $HOME/voxscribe/scripts/engine-daemon.sh install        # the watchdog's agent goes first
sudo $HOME/voxscribe/scripts/engine-daemon.sh rollback       # the watchdog goes first; the launch agents are back
```

**What it does not solve.** With disk encryption on, a restarted Mac runs nothing until its password is typed, and typing it at the screen also logs in, so all starts anyway. It helps only where the disk
was unlocked without a login. Even then the engine waits for PostgreSQL and the model server while those start at login. The calendar is paused until login. The login keychain may stay closed to a system
service, and then tools with a saved password stop working: look at the Tools page after installing, and roll back if they do.

## Common problems

| What | Do |
|---|---|
| The engine is down | `launchctl print gui/$(id -u)/com.voxscribe.engine`, then the end of `engine.log`. PostgreSQL and the model server must run. Then restart |
| The server was restarted | Log in on it: the engine, watchdog, PostgreSQL and models start at login, and not before. Then Status |
| The watchdog keeps restarting it | After three in an hour it gives up by itself. `engine-watchdog.sh pause 60`, find the cause in `engine.log`, or roll back; then `engine-watchdog.sh reset` |
| Films are old or missing | Monitoring, "What Vox follows". Without the TMDB key there are no release days. Memory page, refresh; look for `feeds` in `engine.log` |

## Backup and restore

`$HOME/voxscribe/backups`: every night at 3:40 and before each restart, proven by a restore, kept 30 days; `engine-backup.sh status`. Not in any: the settings file, the
keychain key, the models. Files a person added are in the encrypted copies only (`engine-backup.sh open-copy`). Restore into a **new** database, with the engine stopped:

```sh
$HOME/voxscribe/scripts/engine-service.sh uninstall; $HOME/voxscribe/scripts/engine-watchdog.sh uninstall
createdb -O voxscribe voxscribe_restored && pg_restore --exit-on-error -d voxscribe_restored $HOME/voxscribe/backups/NAME.dump
```

Put the new name into `VOXSCRIBE_DATABASE_URL`, then `engine-service.sh install`, look at the app, and `engine-watchdog.sh install`. Keep the old database until all is well.

A backup still holds the conversations that were deleted after it was made, for as long as it is kept. The engine deletes them again by itself when it starts on a restored
database, from `deleted-conversations.jsonl` in its data folder (identifiers and times, no words): keep that file, and take it along to another computer. `engine.log` then says
`deleted again after a restored backup count=`.
