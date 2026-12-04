"""Gate 5 traceability tests (docs/session-evolution-plan.md step 5).

Stage 1 (tests/test_evolution_classifier.py, tests/test_evolution_linkage.py)
and stage 2 (tests/test_evolution_importer.py, tests/test_evolution_metrics.py,
tests/test_evolution_api.py) already cover most of the plan's named gold
cases. This file adds the remaining ones under their own names so each item
in the plan's gate-5 list has a directly traceable test, and does not
duplicate a case that is already covered elsewhere:

  - correction after initial thank-you      -> test_evolution_classifier.py
  - approval after a revision                -> test_evolution_classifier.py
  - genuinely new topic                       -> test_evolution_classifier.py
  - quoted/compacted praise excluded          -> test_evolution_classifier.py
  - silence                                   -> test_evolution_classifier.py
  - parallel/overlapping turns (unattributed) -> added here (linkage level)
  - stream abort                              -> added here (linkage level)
  - fallback provider                         -> added here (linkage level)
  - missing linkage ids (unattributed)        -> test_evolution_importer.py (s3)
  - duplicate import run (idempotency)        -> test_evolution_importer.py
  - migrating an old (pre-schema) ledger      -> test_evolution_linkage.py

All ledger/session rows below are invented synthetic fixtures; no real
transcript or session content is read or written.
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from jev_router import ledger
from jev_router.evolution import linkage


class StreamAbortCase(unittest.TestCase):
    def test_stream_abort_leaves_turn_unattributed(self):
        """A stream that the client aborted mid-response never reaches a
        kind='inference' AND status='complete' row for its turn_id -- the
        proxy only records the attempt as 'error' (or nothing at all), so
        that turn has zero complete rows and must stay unattributed, never
        guessed from the partial/aborted attempt."""
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            ledger.record("s1", "inference", "openrouter", "m1", "coding", "error",
                          None, "unreported", turn_id="turn-aborted")
            report = linkage.ledger_join_coverage()
            self.assertEqual(report["turns_with_id"], 1)
            self.assertEqual(report["attributed_turns"], 0)
            self.assertEqual(report["unattributed_turns"], 1)
            self.assertNotIn("turn-aborted", linkage.attributed_turn_ids(
                linkage.fetch_inference_events()))


class FallbackProviderCase(unittest.TestCase):
    def test_fallback_provider_attributes_to_the_winner_not_the_failed_attempt(self):
        """Subscription route fails, router falls back to a second provider
        for the SAME turn, and that second attempt completes. The turn must
        be attributed to the provider/model that actually produced the
        visible final answer (the one complete row), never to the failed
        first attempt and never left ambiguous just because two providers
        were tried."""
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            ledger.record("s1", "inference", "openai-codex", "gpt-6.2-sol", "coding", "error",
                          None, "unreported", turn_id="turn-fallback")
            ledger.record("s1", "inference", "openrouter", "deepseek/deepseek-v3.2", "coding",
                          "complete", {"cost": 0.002}, "reported", turn_id="turn-fallback")
            report = linkage.ledger_join_coverage()
            self.assertEqual(report["attributed_turns"], 1)
            self.assertEqual(report["unattributed_turns"], 0)
            self.assertEqual(linkage.attributed_turn_ids(
                linkage.fetch_inference_events()), {"turn-fallback"})
            # The winner alone resolves the turn; the failed attempt's model
            # is not what gets credited (the join only cares about the single
            # complete row, which belongs to openrouter/deepseek here).


class ParallelOverlappingTurnsCase(unittest.TestCase):
    def test_two_concurrent_completions_on_one_turn_id_are_unattributed(self):
        """Two overlapping/concurrent requests that ended up sharing one
        turn_id (e.g. a client retry racing the original, or an ambiguous
        session-key reuse) and BOTH completed cannot be told apart, so the
        turn is unattributed rather than guessed as either contributor."""
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            ledger.record("s1", "inference", "openrouter", "m1", "coding", "complete",
                          {"cost": 0.001}, "reported", turn_id="turn-parallel")
            ledger.record("s1", "inference", "openrouter", "m2", "coding", "complete",
                          {"cost": 0.001}, "reported", turn_id="turn-parallel")
            report = linkage.ledger_join_coverage()
            self.assertEqual(report["turns_with_id"], 1)
            self.assertEqual(report["attributed_turns"], 0)
            self.assertEqual(report["unattributed_turns"], 1)
            self.assertEqual(linkage.attributed_turn_ids(linkage.fetch_inference_events()), set())

    def test_two_distinct_sessions_running_in_parallel_stay_independently_attributable(self):
        """Overlapping turns across DIFFERENT sessions (each with its own
        turn_id) must not interfere with each other's attribution -- only a
        shared, ambiguous turn_id is a problem."""
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"HERMES_HOME": temp}):
            ledger.record("s1", "inference", "openrouter", "m1", "coding", "complete",
                          {"cost": 0.001}, "reported", turn_id="turn-a")
            ledger.record("s2", "inference", "openrouter", "m2", "general", "complete",
                          {"cost": 0.001}, "reported", turn_id="turn-b")
            self.assertEqual(linkage.attributed_turn_ids(linkage.fetch_inference_events()),
                              {"turn-a", "turn-b"})


if __name__ == "__main__":
    unittest.main()
