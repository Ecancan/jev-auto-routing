import os
import tempfile
import time
import unittest
from unittest.mock import patch

from jev_router.evolution import store


class StoreTests(unittest.TestCase):
    def test_upsert_is_idempotent_and_overwrites_in_place(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            with store.connect() as db:
                store.upsert_outcome(db, turn_id="t1", provider="openrouter", model="m", workload="coding",
                                      label="accepted", positive_reasoning=False, reason_code="r1",
                                      rubric_version="v1", answer_ts=1000)
                store.upsert_outcome(db, turn_id="t1", provider="openrouter", model="m", workload="coding",
                                      label="rejected_rework", positive_reasoning=True, reason_code="r2",
                                      rubric_version="v1", answer_ts=1000)
            rows = store.fetch_outcomes_in_window(0)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["label"], "rejected_rework")
            self.assertTrue(rows[0]["positive_reasoning"])

    def test_high_water_mark_round_trips(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            with store.connect() as db:
                self.assertEqual(store.get_high_water_mark(db), 0.0)
                store.set_high_water_mark(db, 1234.0)
            with store.connect() as db:
                self.assertEqual(store.get_high_water_mark(db), 1234.0)
                store.set_high_water_mark(db, 5678.0)
            with store.connect() as db:
                self.assertEqual(store.get_high_water_mark(db), 5678.0)

    def test_reset_clears_only_outcomes_tables_never_events(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            from jev_router import ledger
            ledger.record("s1", "inference", "openrouter", "m", "coding", "complete",
                          {"cost": 0.001}, "reported", turn_id="t1")
            with store.connect() as db:
                store.upsert_outcome(db, turn_id="t1", provider="openrouter", model="m", workload="coding",
                                      label="accepted", positive_reasoning=False, reason_code="r1",
                                      rubric_version="v1", answer_ts=int(time.time()))
                store.set_high_water_mark(db, 42.0)
            with store.connect() as db:
                deleted = store.reset(db)
            self.assertEqual(deleted, 1)
            self.assertEqual(store.fetch_outcomes_in_window(0), [])
            with store.connect() as db:
                self.assertEqual(store.get_high_water_mark(db), 0.0)
                events = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            self.assertEqual(events, 1)  # untouched by reset

    def test_fetch_outcomes_window_bounds(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            with store.connect() as db:
                store.upsert_outcome(db, turn_id="a", provider="p", model="m", workload="w", label="accepted",
                                      positive_reasoning=False, reason_code="r", rubric_version="v1", answer_ts=100)
                store.upsert_outcome(db, turn_id="b", provider="p", model="m", workload="w", label="accepted",
                                      positive_reasoning=False, reason_code="r", rubric_version="v1", answer_ts=200)
            self.assertEqual(len(store.fetch_outcomes_in_window(0)), 2)
            self.assertEqual(len(store.fetch_outcomes_in_window(150)), 1)
            self.assertEqual(len(store.fetch_outcomes_in_window(0, until_ts=150)), 1)


if __name__ == "__main__":
    unittest.main()
