import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from jev_router import ledger
from jev_router.evolution import importer, store


def _make_sessions_db(path, rows):
    """rows: iterable of (session_id, role, content, platform_message_id, timestamp).
    All content here is invented for this test -- never real transcript text."""
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE messages (session_id TEXT, role TEXT, content TEXT, "
        "platform_message_id TEXT, message_id TEXT, timestamp INTEGER)"
    )
    db.executemany(
        "INSERT INTO messages (session_id, role, content, platform_message_id, timestamp) "
        "VALUES (?, ?, ?, ?, ?)",
        rows,
    )
    db.commit()
    db.close()


class ExtractSessionsPureTests(unittest.TestCase):
    def test_groups_by_session_and_keeps_only_user_messages_after_first_answer(self):
        rows = [
            {"session_id": "s1", "role": "user", "content": "hello", "platform_message_id": None, "timestamp": 1},
            {"session_id": "s1", "role": "assistant", "content": "here is an answer",
             "platform_message_id": "pm1", "timestamp": 2},
            {"session_id": "s1", "role": "user", "content": "thanks", "platform_message_id": None, "timestamp": 3},
            {"session_id": "s2", "role": "user", "content": "hi", "platform_message_id": None, "timestamp": 10},
            # s2 never got an assistant reply -- excluded entirely, not "unattributed".
        ]
        sessions = importer.extract_sessions(rows)
        self.assertEqual(set(sessions), {"s1"})
        self.assertEqual(sessions["s1"]["answer_platform_id"], "pm1")
        self.assertEqual(sessions["s1"]["answer_ts"], 2)
        self.assertEqual(sessions["s1"]["subsequent_messages"], ["thanks"])

    def test_assistant_message_with_no_identifier_has_no_answer_platform_id(self):
        rows = [
            {"session_id": "s1", "role": "user", "content": "hi", "platform_message_id": None, "timestamp": 1},
            {"session_id": "s1", "role": "assistant", "content": "answer",
             "platform_message_id": None, "timestamp": 2},
        ]
        sessions = importer.extract_sessions(rows)
        self.assertIsNone(sessions["s1"]["answer_platform_id"])


class FetchLedgerRowsForTurnsTests(unittest.TestCase):
    def test_attributed_only_for_exactly_one_complete_row(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            ledger.record("s1", "inference", "openrouter", "m1", "coding", "complete",
                          {"cost": 0.001}, "reported", turn_id="pm1")
            ledger.record("s2", "inference", "openrouter", "m2", "coding", "complete",
                          {"cost": 0.001}, "reported", turn_id="pm2")
            ledger.record("s2", "inference", "openai-codex", "m3", "coding", "complete",
                          {"prompt_tokens": 1}, "subscription", turn_id="pm2")  # ambiguous
            result = importer.fetch_ledger_rows_for_turns(["pm1", "pm2", "pm-missing"])
            self.assertEqual(result, {"pm1": {"provider": "openrouter", "model": "m1", "workload": "coding"}})


class RunImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"HERMES_HOME": self.temp.name})
        self.env.start(); self.addCleanup(self.env.stop)
        self.sessions_db = os.path.join(self.temp.name, "sessions.db")

    def _seed_ledger_and_sessions(self):
        # s1: attributable, explicit acceptance -> accepted.
        # s2: joins to an ambiguous ledger turn (two completes) -> unattributed.
        # s3: assistant answer with no platform id at all -> unattributed.
        ledger.record("s1", "inference", "openrouter", "m1", "coding", "complete",
                      {"cost": 0.001}, "reported", turn_id="pm1")
        ledger.record("s2", "inference", "openrouter", "m2", "coding", "complete",
                      {"cost": 0.001}, "reported", turn_id="pm2")
        ledger.record("s2", "inference", "openai-codex", "m3", "coding", "complete",
                      {"prompt_tokens": 1}, "subscription", turn_id="pm2")
        _make_sessions_db(self.sessions_db, [
            ("s1", "user", "please write x", None, 1000),
            ("s1", "assistant", "here is x", "pm1", 1001),
            ("s1", "user", "thanks, that works", None, 1002),
            ("s2", "user", "please write y", None, 2000),
            ("s2", "assistant", "here is y", "pm2", 2001),
            ("s2", "user", "ok", None, 2002),
            ("s3", "user", "please write z", None, 3000),
            ("s3", "assistant", "here is z", None, 3001),
        ])

    def test_dry_run_reports_coverage_and_writes_nothing(self):
        self._seed_ledger_and_sessions()
        report = importer.run_import(self.sessions_db, dry_run=True)
        self.assertEqual(report.mode, "dry_run")
        self.assertEqual(report.sessions_found, 3)
        self.assertEqual(report.sessions_with_answer, 2)  # s1, s2 (s3 has no identifier)
        self.assertEqual(report.attributed, 1)  # s1 only
        self.assertEqual(report.unattributed, 2)  # s2 (ambiguous), s3 (no identifier)
        self.assertAlmostEqual(report.coverage, 1 / 3)
        self.assertEqual(store.fetch_outcomes_in_window(0), [])  # dry-run writes nothing

    def test_apply_upserts_attributed_and_unattributed_rows(self):
        self._seed_ledger_and_sessions()
        report = importer.run_import(self.sessions_db, dry_run=False, since_ts=0)
        self.assertEqual(report.mode, "apply")
        self.assertEqual(report.imported, 3)  # s1 attributed + s2, s3 unattributed
        rows = store.fetch_outcomes_in_window(0)
        self.assertEqual(len(rows), 3)
        by_provider = {r["provider"] for r in rows}
        self.assertIn("openrouter", by_provider)
        self.assertIn(store.UNATTRIBUTED_BUCKET, by_provider)
        accepted = [r for r in rows if r["provider"] == "openrouter"]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]["label"], "accepted")
        unattributed_rows = [r for r in rows if r["label"] == store.UNATTRIBUTED_LABEL]
        self.assertEqual(len(unattributed_rows), 2)

    def test_apply_twice_is_idempotent_no_duplicate_rows(self):
        self._seed_ledger_and_sessions()
        importer.run_import(self.sessions_db, dry_run=False, since_ts=0)
        first_count = len(store.fetch_outcomes_in_window(0))
        importer.run_import(self.sessions_db, dry_run=False, since_ts=0)
        second_count = len(store.fetch_outcomes_in_window(0))
        self.assertEqual(first_count, second_count)
        self.assertEqual(second_count, 3)

    def test_apply_without_since_resumes_from_stored_high_water_mark(self):
        self._seed_ledger_and_sessions()
        importer.run_import(self.sessions_db, dry_run=False, since_ts=0)
        with store.connect() as db:
            hwm = store.get_high_water_mark(db)
        self.assertEqual(hwm, 3001)  # the latest answer_ts processed (s3)
        # A resumed run (no --since) with no new data re-scans from the high-water
        # mark and still converges on the same end state (idempotent + resumable).
        report = importer.run_import(self.sessions_db, dry_run=False)
        self.assertEqual(len(store.fetch_outcomes_in_window(0)), 3)
        self.assertGreaterEqual(report.sessions_found, 0)

    def test_reset_clears_outcomes_and_high_water_mark_only(self):
        self._seed_ledger_and_sessions()
        importer.run_import(self.sessions_db, dry_run=False, since_ts=0)
        report = importer.run_reset()
        self.assertEqual(report.mode, "reset")
        self.assertEqual(report.deleted, 3)
        self.assertEqual(store.fetch_outcomes_in_window(0), [])
        with store.connect() as db:
            self.assertEqual(store.get_high_water_mark(db), 0.0)
            events = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        self.assertEqual(events, 3)  # ledger events untouched by reset


if __name__ == "__main__":
    unittest.main()
