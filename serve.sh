#!/bin/sh
# Launch with Hermes's managed Python + dependency closure, without copying OAuth tokens.
set -eu
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
export HERMES_HOME
HERMES_SOURCE="${HERMES_SOURCE:-$HERMES_HOME/hermes-agent}"
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export HERMES_SOURCE SCRIPT_DIR

# Prefer exactly the interpreter Hermes's own launcher execs (it changes across `hermes update`),
# then the newest managed Python; an older leftover interpreter may lack current dependencies.
pick_python() {
  for launcher in "${HERMES_LAUNCHER:-}" "$HOME/.local/bin/hermes" "$(command -v hermes 2>/dev/null || true)"; do
    [ -n "$launcher" ] && [ -f "$launcher" ] || continue
    candidate=$(sed -n 's/^exec \([^ ]*python3[^ ]*\) .*/\1/p' "$launcher" | head -n 1)
    if [ -n "$candidate" ] && [ -x "$candidate" ]; then
      printf '%s\n' "$candidate"; return 0
    fi
  done
  newest=$(ls -d "$HERMES_HOME"/tools/python-*/bin/python3 2>/dev/null | sort -V | tail -n 1)
  if [ -n "$newest" ] && [ -x "$newest" ]; then
    printf '%s\n' "$newest"; return 0
  fi
  return 1
}

if [ "${1:-}" = "--print-python" ]; then
  pick_python; exit $?
fi
if ! python=$(pick_python); then
  printf '%s\n' "Hermes managed Python not found under $HERMES_HOME/tools; is Hermes Agent installed?" >&2
  exit 1
fi
exec "$python" -c 'import os,sys,runpy; sys.path.insert(0,os.environ["HERMES_SOURCE"]); import hermes_bootstrap; sys.path.insert(0,os.environ["SCRIPT_DIR"]); runpy.run_path(os.path.join(os.environ["SCRIPT_DIR"],"proxy.py"),run_name="__main__")' "$@"
