#!/bin/sh
# Standalone by default; opt in to the legacy Hermes dependency closure.
set -eu
# Pre-rename variable names keep working.
: "${ROUTEWISE_PYTHON:=${JEV_ROUTER_PYTHON:-}}"
: "${ROUTEWISE_USE_HERMES:=${JEV_ROUTER_USE_HERMES:-0}}"
export ROUTEWISE_PYTHON ROUTEWISE_USE_HERMES
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
export ROOT

pick_python() {
  if [ -n "${ROUTEWISE_PYTHON:-}" ]; then
    command -v "$ROUTEWISE_PYTHON"; return $?
  fi
  if [ "${ROUTEWISE_USE_HERMES:-0}" = 1 ]; then
    for launcher in "${HERMES_LAUNCHER:-}" "$HOME/.local/bin/hermes" "$(command -v hermes 2>/dev/null || true)"; do
      [ -n "$launcher" ] && [ -f "$launcher" ] || continue
      candidate=$(sed -n 's/^exec \([^ ]*python3[^ ]*\) .*/\1/p' "$launcher" | head -n 1)
      if [ -n "$candidate" ] && [ -x "$candidate" ]; then
        printf '%s\n' "$candidate"; return 0
      fi
    done
    return 1
  fi
  if [ -x "$ROOT/.venv/bin/python" ]; then
    printf '%s\n' "$ROOT/.venv/bin/python"; return 0
  fi
  command -v python3
}

if ! python=$(pick_python); then
  printf '%s\n' 'Python not found; create .venv or set ROUTEWISE_PYTHON (legacy: ROUTEWISE_USE_HERMES=1).' >&2
  exit 1
fi
if [ "${1:-}" = "--print-python" ]; then
  printf '%s\n' "$python"; exit 0
fi
if [ -d "$ROOT/src/routewise" ]; then
  PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
  export PYTHONPATH
fi
if [ "${ROUTEWISE_USE_HERMES:-0}" = 1 ]; then
  HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
  HERMES_SOURCE="${HERMES_SOURCE:-$HERMES_HOME/hermes-agent}"
  export HERMES_HOME HERMES_SOURCE
  exec "$python" -c 'import os,sys,runpy; sys.path.insert(0,os.environ["HERMES_SOURCE"]); import hermes_bootstrap; runpy.run_module("routewise", run_name="__main__", alter_sys=True)' "$@"
fi
exec "$python" -m routewise "$@"
