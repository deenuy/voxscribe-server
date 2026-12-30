#!/bin/bash
# Back to the release before this one, on the machine that runs the engine as a service (docs/RUNBOOK.md). macOS only.
#
#   scripts/rollback.sh --show          what runs now, and what it would go back to. Changes nothing
#   scripts/rollback.sh                 go back to the release before the last deployment
#   scripts/rollback.sh COMMIT_OR_TAG   go back to this one
#
# The watchdog goes first. If it cannot be unloaded, nothing else is done: it would start the engine again in the middle of the change.
# Then a backup, then the engine. No data is lost: changes to the database only add, and an older engine leaves what it does not know.
# A deployment merges the new release into the checkout, so the first parent of that merge is the release before it.
set -euo pipefail
export PATH="/opt/homebrew/bin:/opt/homebrew/opt/postgresql@17/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"

# One function, read whole before it runs: the checkout it changes holds this file.
main() {
  local engine home settings agent target
  engine="$(cd "$(dirname "$0")/.." && pwd)"
  home="${VOXSCRIBE_HOME:-$(dirname "$engine")}"
  settings="$home/.env.server.local"
  agent="gui/$(id -u)/com.voxscribe.watchdog"
  version_of() { git -C "$engine" show "$1:pyproject.toml" | sed -n 's/^version = "\(.*\)"$/\1/p' | head -1; }
  stop() { echo "STOP: $*" >&2; exit 1; }

  [ -x "$home/scripts/engine-service.sh" ] || stop "$home/scripts/engine-service.sh is not there. Nothing was changed."
  if [ $# -gt 0 ] && [ "$1" != --show ]; then target="$1"
  else
    git -C "$engine" rev-parse -q --verify 'HEAD^2' >/dev/null || stop "the last change here was no deployment. Name the commit to go back to. Nothing was changed."
    target='HEAD^1'
  fi
  target="$(git -C "$engine" rev-parse -q --verify "$target^{commit}")" || stop "there is no such release. Nothing was changed."
  [ -z "$(git -C "$engine" status --porcelain --untracked-files=no)" ] || stop "the checkout has changes that are in no commit. Nothing was changed."
  echo "now: $(version_of HEAD), going back to: $(version_of "$target") (${target:0:7})"
  [ "${1:-}" != --show ] || return 0

  echo "1. the watchdog"
  if [ -x "$home/scripts/engine-watchdog.sh" ]; then "$home/scripts/engine-watchdog.sh" uninstall </dev/null; fi
  if launchctl print "$agent" >/dev/null 2>&1; then stop "the watchdog is still loaded. The engine was not changed."; fi
  # As a system service only root can unload it. It leaves a note instead, and then looks at nothing.
  if launchctl print system/com.voxscribe.watchdog >/dev/null 2>&1 && [ ! -f "$home/watchdog/off" ]; then stop "the watchdog is a system service and still watches. The engine was not changed."; fi

  echo "2. a backup"
  "$home/scripts/engine-backup.sh" now "$settings" </dev/null || stop "no good backup. The engine was not changed, and the watchdog is unloaded."

  echo "3. the engine"
  git -C "$engine" switch -q --detach "$target"
  (cd "$engine" && uv sync -q --extra all --extra caramel --extra connectors --extra agents </dev/null)
  SKIP_BACKUP=1 "$home/scripts/engine-service.sh" restart "$settings" </dev/null

  echo "4. what runs now"
  local port health="" _
  port="$(sed -n 's/^VOXSCRIBE_ENGINE_PORT=//p' "$settings" | head -1 | tr -d "\"'")"
  for _ in $(seq 1 30); do health="$(curl -s -m 5 "http://127.0.0.1:$port/v1/health" || true)"; [ -z "$health" ] || break; sleep 2; done
  printf '%s' "$health" | python3 -c 'import json,sys; d=json.load(sys.stdin); print("engine", d["version"], d["status"])' || stop "the engine does not answer. Look into its log."
  echo "The outside check hears nothing now: pause it at its service."
  echo "An engine that has GET /health can be watched again: $home/scripts/engine-watchdog.sh install"
}
main "$@"; exit
