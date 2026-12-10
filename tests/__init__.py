"""Test sandbox bootstrap, shared by pytest (conftest.py) and plain unittest.

``python -m unittest tests.test_x`` never loads conftest.py, but it always
imports this package first, so the sandbox lives here. Without it a unittest
run writes fixtures (e.g. a one-row capability matrix) into the live
``var/`` directory of the checkout it runs from.
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

if not os.environ.get("ROUTEWISE_TEST_SANDBOX"):
    _SANDBOX = tempfile.mkdtemp(prefix="routewise-tests-")
    os.environ["ROUTEWISE_TEST_SANDBOX"] = _SANDBOX
    # Machine state (ledger, token, config) must never touch the real ~/.hermes.
    os.environ.setdefault("HERMES_HOME", _SANDBOX)
    os.environ.setdefault("XDG_CONFIG_HOME", str(Path(_SANDBOX) / "config"))
    os.environ.setdefault("ROUTEWISE_GO_CONSOLE", "0")  # never shell out to a real Console sign-in
    # Generated files: never the checkout's own var/ (a deployed install serves from it).
    var = os.environ.get("ROUTEWISE_VAR_DIR")
    if not var or Path(var).resolve() == (ROOT / "var").resolve():
        os.environ["ROUTEWISE_VAR_DIR"] = str(Path(_SANDBOX) / "var")
    # A service shell may export these; the account tests expect the seeded defaults.
    for name in ("ROUTEWISE_MATRIX", "ROUTEWISE_DASHBOARD_HOST",
                 "ROUTEWISE_DASHBOARD_EMAIL", "ROUTEWISE_DASHBOARD_PASSWORD"):
        os.environ.pop(name, None)
        os.environ.pop(name.replace("ROUTEWISE_", "JEV_ROUTER_"), None)
