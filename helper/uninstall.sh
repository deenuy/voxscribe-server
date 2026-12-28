#!/bin/bash
# Remove what install.sh installed, the helper's own folder, and the permission it was given. Calendars and
# reminders are not touched.
set -euo pipefail
label=com.voxscribe.calendar-helper
launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
for service in Calendar Reminders; do tccutil reset "$service" "$label" >/dev/null 2>&1 || true; done
rm -f "$HOME/Library/LaunchAgents/$label.plist"
rm -rf "$HOME/Applications/VoxScribe Calendar Helper.app"
rm -rf "$HOME/Library/Application Support/VoxScribe Calendar Helper"
echo "removed"
