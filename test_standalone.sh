#!/bin/bash
set -e
tmp=$(mktemp -d)
echo "Working in $tmp"
cd "$tmp"
# Clone the repo (or copy)
cp -r /Users/ecancan/Projects/jev-auto-standalone/* .
rm -rf .git
export HOME="$tmp/home"
export XDG_CONFIG_HOME="$HOME/.config"
mkdir -p "$XDG_CONFIG_HOME"
echo "Creating venv"
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip && .venv/bin/pip install -q .
echo "Installing OpenCode provider"
JEV_ROUTER_PYTHON=.venv/bin/python .venv/bin/python -m jev_router.install --opencode
# Start server in background
export JEV_ROUTER_PYTHON=.venv/bin/python
scripts/serve.sh &
pid=$!
sleep 2
# Test health
curl -f http://127.0.0.1:8766/health
curl -f http://127.0.0.1:8766/v1/models
# Kill server
kill $pid
wait $pid 2>/dev/null