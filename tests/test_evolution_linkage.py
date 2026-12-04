import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jev_router import ledger
from jev_router.evolution import linkage


class LinkageSchemaTests(unittest.TestCase):
    def test_turn_id_migration_applies_cleanly_to_a_fresh_ledger(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            ledger.record("s1", "inference", "openrouter", "m", "coding", "complete",
                          {"cost": 0.001}, "reported", turn_id="t1")
            with ledger.connect() as db:
                columns = {row[1] for row in db.execute("PRAGMA table_info(events)")}
            self.assertIn("turn_id", columns)
            report = ledger.snapshot()
            self.assertEqual(report["totals"]["calls"], 1)

    def test_turn_id_migration_applies_cleanly_to_a_ledger_with_pre_existing_rows(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            # Simulate an older ledger file written before this column existed: insert a
            # row the old way (no turn_id kwarg at all), then confirm later reads/writes
            # on the SAME file do not lose it and the new column lands without error.
            ledger.record("old", "inference", "openai-codex", "m", "general", "complete",
                          {"prompt_tokens": 1, "completion_tokens": 1}, "subscription")
            ledger.record("new", "inference", "openrouter", "m2", "coding", "complete",
                          {"cost": 0.002}, "reported", turn_id="t2")
            db_path = Path(temp) / "jev-auto-usage.sqlite3"
            self.assertTrue(db_path.is_file())
            with ledger.connect() as db:
                rows = db.execute("SELECT session, turn_id FROM events ORDER BY id").fetchall()
            self.assertEqual(rows, [("old", ""), ("new", "t2")])

    def test_join_coverage_pure_function_on_synthetic_rows(self):
        rows = [
            {"kind": "decision", "status": "complete", "turn_id": ""},  # never a candidate
            {"kind": "inference", "status": "error", "turn_id": "t1"},   # failed attempt
            {"kind": "inference", "status": "complete", "turn_id": "t1"},  # the one that answered
            {"kind": "inference", "status": "complete", "turn_id": "t2"},  # clean single turn
            {"kind": "inference", "status": "error", "turn_id": "t3"},   # every attempt failed
            {"kind": "inference", "status": "complete", "turn_id": "t4"},  # ambiguous: two completes
            {"kind": "inference", "status": "complete", "turn_id": "t4"},
            {"kind": "inference", "status": "complete", "turn_id": ""},  # no turn_id at all
        ]
        report = linkage.join_coverage(rows)
        self.assertEqual(report["inference_events"], 7)
        self.assertEqual(report["without_turn_id"], 1)
        self.assertEqual(report["turns_with_id"], 4)
        self.assertEqual(report["attributed_turns"], 2)   # t1, t2
        self.assertEqual(report["unattributed_turns"], 2)  # t3 (zero), t4 (two)
        self.assertAlmostEqual(report["coverage"], 0.5)

    def test_join_coverage_with_no_turns_returns_null_coverage(self):
        report = linkage.join_coverage([{"kind": "decision", "status": "complete", "turn_id": "x"}])
        self.assertEqual(report["inference_events"], 0)
        self.assertIsNone(report["coverage"])

    def test_attributed_turn_ids_matches_join_coverage_count(self):
        rows = [
            {"kind": "inference", "status": "complete", "turn_id": "a"},
            {"kind": "inference", "status": "complete", "turn_id": "b"},
            {"kind": "inference", "status": "complete", "turn_id": "b"},
        ]
        self.assertEqual(linkage.attributed_turn_ids(rows), {"a"})
        self.assertEqual(linkage.join_coverage(rows)["attributed_turns"], 1)

    def test_ledger_join_coverage_against_real_sandboxed_ledger(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            ledger.record("s1", "inference", "openrouter", "m", "coding", "error",
                          None, "unreported", turn_id="turn-a")
            ledger.record("s1", "inference", "openrouter", "m2", "coding", "complete",
                          {"cost": 0.001}, "reported", turn_id="turn-a")
            ledger.record("s2", "inference", "openai-codex", "m3", "general", "complete",
                          {"prompt_tokens": 1, "completion_tokens": 1}, "subscription")  # no turn_id
            report = linkage.ledger_join_coverage()
            self.assertEqual(report["turns_with_id"], 1)
            self.assertEqual(report["attributed_turns"], 1)
            self.assertEqual(report["without_turn_id"], 1)
            self.assertEqual(report["coverage"], 1.0)


if __name__ == "__main__":
    unittest.main()
