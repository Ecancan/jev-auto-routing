"""Test bootstrap: put the package on sys.path and keep state in a sandbox.

Every test module imports ``routewise.<module>``; nothing resolves from the
process working directory any more.
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Machine state (ledger, token, config) must never touch the real ~/.hermes.
_SANDBOX = tempfile.mkdtemp(prefix="routewise-tests-")
os.environ.setdefault("HERMES_HOME", _SANDBOX)
os.environ.setdefault("XDG_CONFIG_HOME", str(Path(_SANDBOX) / "config"))
os.environ.setdefault("ROUTEWISE_GO_CONSOLE", "0")  # never shell out to a real Console sign-in
os.environ.setdefault("ROUTEWISE_VAR_DIR", str(Path(_SANDBOX) / "var"))
