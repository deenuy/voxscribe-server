#!/bin/bash
# Remove what install.sh installed, and the helper's own folder. Calendars and reminders are not touched.
set -euo pipefail
label=com.voxscribe.calendar-helper
launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$label.plist"
rm -rf "$HOME/Applications/VoxScribe Calendar Helper.app"
rm -rf "$HOME/Library/Application Support/VoxScribe Calendar Helper"
echo "removed. To forget the permission too: tccutil reset Calendar $label; tccutil reset Reminders $label"
