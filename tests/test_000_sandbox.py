"""Sorted first on purpose: ``python -m unittest discover -s tests`` imports
test modules as top-level modules (never the ``tests`` package, never
conftest.py), so this module applies the sandbox before any other test
module can touch ``var/`` or the ledger. A worker once ran exactly that inside
the deployed checkout and overwrote its live capability matrix."""
import os
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tests  # noqa: E402,F401  (side effect: sandboxed state directories)


class SandboxTests(unittest.TestCase):
    def test_state_is_sandboxed(self):
        root = Path(__file__).resolve().parents[1]
        var = Path(os.environ["ROUTEWISE_VAR_DIR"]).resolve()
        self.assertNotEqual(var, (root / "var").resolve())
        self.assertTrue(os.environ.get("ROUTEWISE_TEST_SANDBOX"))
