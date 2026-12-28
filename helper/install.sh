#!/bin/bash
# Install the helper for the signed-in person on the Mac that runs the engine:
#   ~/Applications/VoxScribe Calendar Helper.app
#   ~/Library/LaunchAgents/com.voxscribe.calendar-helper.plist   keeps it running in the desktop session
# It installs nothing else and asks for no permission. A build with a new signature has to be allowed again.
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" -ne 0 ] || { echo "run this as the person who owns the calendars, not as root" >&2; exit 1; }
label=com.voxscribe.calendar-helper
app="$HOME/Applications/VoxScribe Calendar Helper.app"
agent="$HOME/Library/LaunchAgents/$label.plist"
session="gui/$(id -u)"

launchctl print "$session" >/dev/null 2>&1 || { echo "nobody is signed in at this Mac's desktop: sign in there first" >&2; exit 1; }
./build.sh
launchctl bootout "$session/$label" 2>/dev/null || true
mkdir -p "$HOME/Applications" "$HOME/Library/LaunchAgents"
rm -rf "$app"
cp -R "build/VoxScribe Calendar Helper.app" "$app"

rm -f "$agent"
plutil -create xml1 "$agent"
plutil -insert Label -string "$label" "$agent"
plutil -insert ProgramArguments -array "$agent"
plutil -insert ProgramArguments.0 -string "$app/Contents/MacOS/calendar-helper" "$agent"
plutil -insert ProgramArguments.1 -string --background "$agent"
plutil -insert AssociatedBundleIdentifiers -string "$label" "$agent"
plutil -insert LimitLoadToSessionType -string Aqua "$agent"
plutil -insert RunAtLoad -bool true "$agent"
plutil -insert KeepAlive -dictionary "$agent"
plutil -insert KeepAlive.SuccessfulExit -bool false "$agent"
chmod 644 "$agent"

# The old copy may take a moment to leave.
for try in 1 2 3 4 5; do
  launchctl bootstrap "$session" "$agent" 2>/dev/null && break
  [ "$try" -lt 5 ] || { echo "launchd did not accept $agent" >&2; exit 1; }
  sleep 1
done
echo "installed: $app"
echo "Now, at this Mac's screen: open \"VoxScribe Calendar Helper\" in Applications in your home folder,"
echo "press \"Ask for access\", and allow calendars and then reminders."
