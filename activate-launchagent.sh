#!/bin/bash
# Run in YOUR OWN terminal (Hermes blocks launchctl from inside its gateway).
# Switches MarsAgent's Jev proxy from the hand-started process to the LaunchAgent.
set -u
PLIST=$HOME/Library/LaunchAgents/com.local.jev-auto.plist
cp "$HOME/.hermes/cache/scratch/mars-build/com.local.jev-auto.plist" "$PLIST"
plutil -lint "$PLIST" || exit 1
launchctl bootout "gui/$(id -u)/com.local.jev-auto" 2>/dev/null
for pid in $(lsof -nP -t -iTCP:8766 -sTCP:LISTEN -a -c python3 2>/dev/null); do kill "$pid"; done
sleep 2
launchctl bootstrap "gui/$(id -u)" "$PLIST" && echo "LaunchAgent yüklendi"
sleep 6
echo "health: $(curl -s http://127.0.0.1:8766/health)"
launchctl print "gui/$(id -u)/com.local.jev-auto" 2>/dev/null | grep -E "^\s*(state|pid) =" | head -2
