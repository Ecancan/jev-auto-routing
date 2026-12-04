import unittest

from jev_router.evolution import metrics


def _row(provider, model, workload, label, ts, positive_reasoning=False):
    return {"provider": provider, "model": model, "workload": workload, "label": label,
            "positive_reasoning": positive_reasoning, "answer_ts": ts}


DAY = 86400


class ComputeAggregateTests(unittest.TestCase):
    def test_gate5_fixture_75_percent_rate_and_40_percent_coverage(self):
        # Current window: A=3, R=1, unknown=6 -> 10 attributable answers.
        rows = []
        for i in range(3):
            rows.append(_row("openrouter", "m1", "coding", "accepted", 100 + i))
        rows.append(_row("openrouter", "m1", "coding", "rejected_rework", 110))
        for i in range(6):
            rows.append(_row("openrouter", "m1", "coding", "unknown", 120 + i))
        # Prior window: A=2, R=2 (2/4 -> 50%).
        for i in range(2):
            rows.append(_row("openrouter", "m1", "coding", "accepted", -100 + i))
        for i in range(2):
            rows.append(_row("openrouter", "m1", "coding", "rejected_rework", -110 + i))

        out = metrics.compute_aggregate(
            rows, window_start=0, window_end=1000,
            prior_window_start=-1000, prior_window_end=0,
            min_sample=4,
        )
        self.assertEqual(len(out), 1)
        row = out[0]
        self.assertEqual(row["provider"], "openrouter")
        self.assertEqual(row["model"], "m1")
        self.assertEqual(row["workload"], "coding")
        self.assertEqual(row["accepted"], 3)
        self.assertEqual(row["rejected_rework"], 1)
        self.assertEqual(row["unknown"], 6)
        self.assertEqual(row["unattributed"], 0)
        self.assertAlmostEqual(row["first_pass_rate"], 0.75)
        self.assertAlmostEqual(row["coverage"], 0.4)  # (A+R)/(A+R+unknown) = 4/10
        self.assertAlmostEqual(row["prior_window"]["first_pass_rate"], 0.5)
        self.assertEqual(row["delta_pp"], 25.0)
        self.assertEqual(row["min_sample"], 4)

    def test_delta_suppressed_below_min_sample(self):
        rows = [
            _row("openrouter", "m1", "coding", "accepted", 100),
            _row("openrouter", "m1", "coding", "rejected_rework", 101),
            _row("openrouter", "m1", "coding", "accepted", -100),
            _row("openrouter", "m1", "coding", "rejected_rework", -101),
        ]
        out = metrics.compute_aggregate(
            rows, window_start=0, window_end=1000,
            prior_window_start=-1000, prior_window_end=0,
            min_sample=10,  # both windows have sample=2, below this
        )
        self.assertIsNone(out[0]["delta_pp"])
        self.assertIsNotNone(out[0]["first_pass_rate"])  # rate itself is still shown

    def test_null_first_pass_rate_when_no_explicit_verdicts(self):
        rows = [_row("openrouter", "m1", "coding", "unknown", 100) for _ in range(5)]
        out = metrics.compute_aggregate(
            rows, window_start=0, window_end=1000,
            prior_window_start=-1000, prior_window_end=0,
            min_sample=1,
        )
        self.assertIsNone(out[0]["first_pass_rate"])
        self.assertEqual(out[0]["coverage"], 0.0)
        self.assertIsNone(out[0]["delta_pp"])

    def test_positive_reasoning_counted_separately_never_extra_vote(self):
        rows = [
            _row("openrouter", "m1", "coding", "rejected_rework", 100, positive_reasoning=True),
            _row("openrouter", "m1", "coding", "accepted", 101, positive_reasoning=True),
        ]
        out = metrics.compute_aggregate(
            rows, window_start=0, window_end=1000,
            prior_window_start=-1000, prior_window_end=0,
            min_sample=1,
        )
        row = out[0]
        self.assertEqual(row["accepted"], 1)
        self.assertEqual(row["rejected_rework"], 1)
        self.assertEqual(row["positive_reasoning"], 2)
        self.assertAlmostEqual(row["first_pass_rate"], 0.5)  # praise never adds an extra accept

    def test_unattributed_bucket_is_its_own_group_never_mixed_into_a_real_model(self):
        rows = [
            _row("openrouter", "m1", "coding", "accepted", 100),
            _row("unattributed", "unattributed", "unattributed", "unattributed", 100),
            _row("unattributed", "unattributed", "unattributed", "unattributed", 101),
        ]
        out = metrics.compute_aggregate(
            rows, window_start=0, window_end=1000,
            prior_window_start=-1000, prior_window_end=0,
            min_sample=1,
        )
        groups = {(r["provider"], r["model"], r["workload"]): r for r in out}
        self.assertEqual(groups[("openrouter", "m1", "coding")]["unattributed"], 0)
        unattributed_row = groups[("unattributed", "unattributed", "unattributed")]
        self.assertEqual(unattributed_row["unattributed"], 2)
        self.assertEqual(unattributed_row["accepted"], 0)
        self.assertIsNone(unattributed_row["first_pass_rate"])

    def test_rows_outside_both_windows_are_ignored(self):
        rows = [
            _row("openrouter", "m1", "coding", "accepted", -5000),  # before prior window
            _row("openrouter", "m1", "coding", "accepted", 5000),  # after current window
        ]
        out = metrics.compute_aggregate(
            rows, window_start=0, window_end=1000,
            prior_window_start=-1000, prior_window_end=0,
            min_sample=1,
        )
        self.assertEqual(out, [])


if __name__ == "__main__":
    unittest.main()
