#!/bin/bash
# The worker of the VoxScribe engine as a service of its own: the process in which Career Scout works (docs/career-scout.md). macOS only.
#
#   scripts/worker-service.sh install   [ENV_FILE]   write the launch agent and start the worker
#   scripts/worker-service.sh status    [ENV_FILE]   is it running
#   scripts/worker-service.sh restart                stop and start. What it was doing goes on where it was
#   scripts/worker-service.sh uninstall              stop it and remove the launch agent. The engine does its work then, as before
#   scripts/worker-service.sh run       [ENV_FILE]   what launchd runs: the worker in the foreground
#
# It uses the settings file of the engine's own service and the checkout that this names (VOXSCRIBE_SERVER_DIR). It opens no port, changes
# no table and takes no part in a conversation. launchd gives it a lower priority than the engine. Nothing of the settings file is printed.
set -euo pipefail

LABEL=com.voxscribe.worker
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_DIR="$HOME/Library/Logs/voxscribe"
DOMAIN="gui/$(id -u)"

cmd="${1:-}"
ENV_FILE="${2:-$APP_DIR/.env.server.local}"
case "$ENV_FILE" in /*) ;; *) ENV_FILE="$PWD/$ENV_FILE" ;; esac

say() { printf '  [WORKER] %s\n' "$*"; }
die() { printf '  [WORKER] %s\n' "$*" >&2; exit 1; }
get() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | sed -e "s/^[\"']//" -e "s/[\"']\$//"; }
loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

check_settings() {
  [ -f "$ENV_FILE" ] || die "settings file not found: $ENV_FILE"
  [ -n "$(get VOXSCRIBE_DATABASE_URL)" ] || die "VOXSCRIBE_DATABASE_URL is not set in $ENV_FILE"
  SERVER_DIR="$(get VOXSCRIBE_SERVER_DIR)"; SERVER_DIR="${SERVER_DIR:-$(cd "$(dirname "$ENV_FILE")" && pwd)/engine}"
  case "$SERVER_DIR" in /*) ;; *) SERVER_DIR="$(dirname "$ENV_FILE")/$SERVER_DIR" ;; esac
  [ -x "$SERVER_DIR/.venv/bin/python" ] && [ -f "$SERVER_DIR/app/local/worker.py" ] || die "no engine with a worker in $SERVER_DIR"
}

case "$cmd" in
  run)
    check_settings
    while IFS= read -r line; do export "$line"; done < <(grep -E '^(VOXSCRIBE|OLLAMA)_[A-Z0-9_]*=' "$ENV_FILE")
    cd "$SERVER_DIR"
    exec "$SERVER_DIR/.venv/bin/python" -m app.local.worker
    ;;

  install)
    check_settings
    case "$APP_DIR/ $SERVER_DIR/ $ENV_FILE" in
      *"$HOME/Documents/"*|*"$HOME/Desktop/"*|*"$HOME/Downloads/"*) die "macOS does not let a launch agent read ~/Documents, ~/Desktop or ~/Downloads" ;;
    esac
    mkdir -p "$LOG_DIR" "$(dirname "$PLIST")"
    sed -e "s#@LABEL@#$LABEL#g" -e "s#@SCRIPT@#$APP_DIR/scripts/worker-service.sh#g" -e "s#@ENV_FILE@#$ENV_FILE#g" -e "s#@DIR@#$APP_DIR#g" -e "s#@LOG@#$LOG_DIR/worker.log#g" \
      "$APP_DIR/scripts/worker-service.plist" > "$PLIST"
    if loaded; then launchctl bootout "$DOMAIN/$LABEL" || true; sleep 1; fi
    launchctl bootstrap "$DOMAIN" "$PLIST"
    say "installed $LABEL (log $LOG_DIR/worker.log)"
    ;;

  restart)
    loaded || die "$LABEL is not installed. Run: scripts/worker-service.sh install"
    launchctl kill SIGTERM "$DOMAIN/$LABEL" || true
    say "told to stop; launchd starts it again"
    ;;

  uninstall)
    if loaded; then launchctl bootout "$DOMAIN/$LABEL" || true; fi
    rm -f "$PLIST"
    say "removed $LABEL (settings, database and logs are left as they are)"
    ;;

  status)
    check_settings
    if loaded; then say "launch agent: loaded ($(launchctl print "$DOMAIN/$LABEL" | grep -m1 -E '^[[:space:]]*state = ' | sed 's/.*= //'))"; else say "launch agent: not installed"; exit 1; fi
    say "workers at work: $(pgrep -f 'app\.local\.worker' | wc -l | tr -d ' ') (must be 1)"
    ;;

  *)
    sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
    ;;
esac
