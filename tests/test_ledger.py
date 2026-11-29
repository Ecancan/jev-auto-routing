import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jev_router import ledger, router


class LedgerTests(unittest.TestCase):
    def test_persistent_reporting_and_unknown_cost(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            ledger.record("opaque", "decision", "openrouter", "typesafe/jev-1.13", "routing",
                          "complete", {"input_tokens": 200, "output_tokens": 9, "cost": 0.001}, "reported")
            ledger.record("opaque", "inference", "openrouter", "test/model", "coding",
                          "complete", {"prompt_tokens": 1000, "completion_tokens": 60, "cost": 0.004}, "reported")
            ledger.record("opaque", "inference", "openai-codex", "test/sol", "general",
                          "complete", {"prompt_tokens": 5, "completion_tokens": 2}, "subscription")
            report = ledger.snapshot()
            self.assertEqual(report["totals"]["calls"], 2)
            self.assertEqual(report["totals"]["decisions"], 1)
            self.assertEqual(report["totals"]["unknown_cost"], 1)
            self.assertAlmostEqual(report["totals"]["known_cost"], 0.005)
            self.assertEqual(report["totals"]["input_tokens"], 1205)
            self.assertEqual(report["recent"][0]["cost_basis"], "subscription")
            self.assertEqual(os.stat(Path(temp) / "jev-auto-usage.sqlite3").st_mode & 0o777, 0o600)
            self.assertTrue(report["daily"])

    def test_decisions_expose_reported_usage_without_prompt_to_ledger(self):
        cfg = router.read_config()
        usage = []
        class Response(io.BytesIO):
            pass
        def opener(request, timeout):
            answers = {k: {"choice": next(iter(v["criteria"])), "confidence": 0.91,
                           "type": "choice"} for k, v in router.QUESTIONS.items()}
            return Response(json.dumps({"answers": answers,
                                        "usage": {"cost": 0.00001, "input_tokens": 42}}).encode())
        router.decide_remote("private input", None, cfg, "key", opener, usage.append)
        self.assertEqual(usage, [{"cost": 0.00001, "input_tokens": 42}])
        def choose(request, timeout):
            return Response(json.dumps({"answers": {"model": {"choice": "m2", "confidence": 0.9,
                                      "type": "choice"}}, "usage": {"cost": 0.00002}}).encode())
        selected, reason = router.select_candidate("private input", {"m1": "one", "m2": "two"},
                                                 cfg, "key", "m1", choose, usage.append)
        self.assertEqual((selected, reason), ("m2", "jev_model"))
        self.assertEqual(usage[-1]["cost"], 0.00002)


if __name__ == "__main__":
    unittest.main()
