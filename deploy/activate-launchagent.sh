#!/bin/bash
# macOS: install/refresh the Jev Auto LaunchAgent. Run in your own terminal (Hermes blocks
# launchctl from inside its gateway). Expects the project at ~/jev-router.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
PLIST=$HOME/Library/LaunchAgents/com.local.jev-auto.plist
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/.hermes/logs"
sed "s#__HOME__#$HOME#g" "$HERE/com.local.jev-auto.plist.template" > "$PLIST"
plutil -lint "$PLIST" || exit 1
launchctl bootout "gui/$(id -u)/com.local.jev-auto" 2>/dev/null
for pid in $(lsof -nP -t -iTCP:8766 -sTCP:LISTEN -a -c python3 2>/dev/null); do kill "$pid"; done
sleep 2
launchctl bootstrap "gui/$(id -u)" "$PLIST" && echo "LaunchAgent yüklendi"
sleep 6
echo "health: $(curl -s http://127.0.0.1:8766/health)"
launchctl print "gui/$(id -u)/com.local.jev-auto" 2>/dev/null | grep -E "^\s*(state|pid) =" | head -2
