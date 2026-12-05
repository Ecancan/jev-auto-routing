#!/bin/sh
# Launch the loopback provider with Hermes's managed Python + dependency
# closure, without copying OAuth tokens anywhere.
#
# Layout-agnostic: the package is found next to this script (repo checkout,
# with src/ on the path) or installed in site-packages.
set -eu
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
export HERMES_HOME
HERMES_SOURCE="${HERMES_SOURCE:-$HERMES_HOME/hermes-agent}"
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
export HERMES_SOURCE ROOT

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

# A repo checkout keeps the package under src/; an installed copy needs no path.
if [ -d "$ROOT/src/jev_router" ]; then
  PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
  export PYTHONPATH
fi

exec "$python" -c 'import os,sys,runpy; sys.path.insert(0,os.environ["HERMES_SOURCE"]); import hermes_bootstrap; runpy.run_module("jev_router", run_name="__main__", alter_sys=True)' "$@"
