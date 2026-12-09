import time
import unittest

from jev_router import pool, router

CFG = {"routing_mode": "subscription_pool", "pool": {}}
MATRIX = [
    {"provider": "openai-codex", "model": "gpt-big", "available": True, "quota_cost": 0.8,
     "quality": {"coding": 0.95, "general": 0.90}},
    {"provider": "openai-codex", "model": "gpt-small", "available": True, "quota_cost": 0.2,
     "quality": {"coding": 0.60, "general": 0.55}},
    {"provider": "anthropic", "model": "claude-big", "available": True, "quota_cost": 0.8,
     "quality": {"coding": 0.94, "general": 0.88}},
    {"provider": "anthropic", "model": "claude-small", "available": True, "quota_cost": 0.2,
     "quality": {"coding": 0.70, "general": 0.60}},
    {"provider": "opencode-console", "model": "oc-mid", "available": True, "quota_cost": 0.4,
     "quality": {"coding": 0.90, "general": 0.80}},
    {"provider": "opencode-console", "model": "oc-blocked", "available": False, "quota_cost": 0.1,
     "quality": {"coding": 0.99, "general": 0.99}},
]
DAY = 86400


def even_shares():
    return {DAY: {"openai-codex": 1 / 3, "anthropic": 1 / 3, "opencode-console": 1 / 3}}


class PoolTests(unittest.TestCase):
    def setUp(self):
        pool._RECENT.clear()

    def test_unavailable_models_never_ranked(self):
        ranked = pool.rank("coding", "hard", MATRIX, CFG, shares=even_shares())
        self.assertNotIn("oc-blocked", [c.model for c in ranked])

    def test_family_rule_drops_claude_and_gpt_from_wrong_providers(self):
        matrix = MATRIX + [
            {"provider": "opencode-console", "model": "opencode-go/claude-haiku-5-5",
             "available": True, "quota_cost": 0.1, "quality": {"coding": 0.99, "general": 0.99}},
            {"provider": "opencode-console", "model": "opencode-go/gpt-6-luna",
             "available": True, "quota_cost": 0.1, "quality": {"coding": 0.99, "general": 0.99}},
            {"provider": "openrouter", "model": "anthropic/claude-opus-4.6",
             "available": True, "quota_cost": 0.0, "quality": {"coding": 0.99, "general": 0.99}},
            {"provider": "openrouter", "model": "openai/gpt-5",
             "available": True, "quota_cost": 0.0, "quality": {"coding": 0.99, "general": 0.99}},
        ]
        cfg = {"routing_mode": "subscription_pool",
               "pool": {"target_share": {"openai-codex": 0.25, "anthropic": 0.25,
                                         "opencode-console": 0.25, "openrouter": 0.25}}}
        ranked = pool.rank("coding", "hard", matrix, cfg, shares=even_shares())
        models = {(c.provider, c.model) for c in ranked}
        self.assertNotIn(("opencode-console", "opencode-go/claude-haiku-5-5"), models)
        self.assertNotIn(("opencode-console", "opencode-go/gpt-6-luna"), models)
        self.assertNotIn(("openrouter", "anthropic/claude-opus-4.6"), models)
        self.assertNotIn(("openrouter", "openai/gpt-5"), models)
        # The family-correct rows survive.
        self.assertIn(("anthropic", "claude-big"), models)
        self.assertIn(("openai-codex", "gpt-big"), models)

    def test_overused_subscription_loses_to_comparable_one(self):
        # Codex has done 70 % of recent work: its slightly better model must yield to Claude.
        shares = {DAY: {"openai-codex": 0.70, "anthropic": 0.15, "opencode-console": 0.15}}
        top = pool.rank("coding", "hard", MATRIX, CFG, shares=shares)[0]
        self.assertEqual(top.provider, "anthropic")

    def test_balanced_use_keeps_best_model(self):
        top = pool.rank("coding", "hard", MATRIX, CFG, shares=even_shares())[0]
        self.assertEqual(top.model, "gpt-big")

    def test_hard_limit_excludes_subscription(self):
        now = time.time()
        limits = {"openai-codex": [{"label": "Weekly", "used_percent": 97, "reset_at": now + 3600}]}
        ranked = pool.rank("coding", "hard", MATRIX, CFG, shares=even_shares(), limits=limits, now=now)
        self.assertNotIn("openai-codex", {c.provider for c in ranked})

    def test_fast_burn_rate_is_penalised_before_the_limit(self):
        now = time.time()
        # 55 % of the week used after ~1 day: pace ~3.9, below the hard limit but unsustainable.
        burning = {"openai-codex": [{"label": "Weekly", "used_percent": 55, "reset_at": now + 6 * DAY}]}
        calm = {"openai-codex": [{"label": "Weekly", "used_percent": 55, "reset_at": now + 0.5 * DAY}]}
        fast = pool.rank("coding", "hard", MATRIX, CFG, shares=even_shares(), limits=burning, now=now)
        slow = pool.rank("coding", "hard", MATRIX, CFG, shares=even_shares(), limits=calm, now=now)
        score = lambda ranked: next(c.score for c in ranked if c.model == "gpt-big")
        self.assertLess(score(fast), score(slow))
        self.assertNotEqual(fast[0].provider, "openai-codex")

    def test_rolling_and_monthly_windows_have_lengths(self):
        now = time.time()
        used, pace = pool.window_pressure([{"label": "Rolling window", "used_percent": 50, "reset_at": now + 4 * 3600},
                                           {"label": "Monthly", "used_percent": 10, "reset_at": now + 15 * DAY}], now)
        self.assertAlmostEqual(used, 0.5)
        self.assertGreater(pace, 2.0)  # half the rolling window used in its first fifth

    def test_cooling_down_credential_excluded(self):
        ranked = pool.rank("coding", "hard", MATRIX, CFG, shares=even_shares(),
                           available=lambda p: p != "anthropic")
        self.assertNotIn("anthropic", {c.provider for c in ranked})

    def test_simple_prompts_prefer_cheaper_models(self):
        hard = pool.rank("general", "hard", MATRIX, CFG, shares=even_shares())[0]
        simple = pool.rank("general", "simple", MATRIX, CFG, shares=even_shares())[0]
        self.assertGreater(hard.quota_cost, simple.quota_cost)

    def test_recency_rotates_between_near_ties(self):
        first = pool.rank("coding", "hard", MATRIX, CFG, shares=even_shares())[0]
        for _ in range(3):
            pool.remember(first.provider, first.model)
        again = pool.rank("coding", "hard", MATRIX, CFG, shares=even_shares())[0]
        self.assertNotEqual((first.provider, first.model), (again.provider, again.model))

    def test_shortlist_is_diverse(self):
        short = pool.shortlist(pool.rank("coding", "hard", MATRIX, CFG, shares=even_shares()),
                               {"pool": {"shortlist_size": 4, "per_subscription": 1}})
        self.assertEqual(len({c.provider for c in short}), 3)

    def test_usage_shares_weight_expensive_models(self):
        now = time.time()
        rows = [(now - 60, "openai-codex", "gpt-big", 1000, 100), (now - 60, "anthropic", "claude-small", 1000, 100)]
        shares = pool.usage_shares(rows, MATRIX, now, prior=0,
                                   providers=["openai-codex", "anthropic", "opencode-console"])[DAY]
        self.assertGreater(shares["openai-codex"], shares["anthropic"])
        self.assertAlmostEqual(sum(shares.values()), 1.0)

    def test_old_usage_outside_window_ignored(self):
        now = time.time()
        rows = [(now - 3 * DAY, "openai-codex", "gpt-big", 10 ** 6, 10 ** 5)]
        shares = pool.usage_shares(rows, MATRIX, now, providers=["openai-codex", "anthropic", "opencode-console"])
        self.assertAlmostEqual(shares[DAY]["openai-codex"], 1 / 3)

    def test_measured_score_beats_equal_imputed_score(self):
        matrix = [
            {"provider": "anthropic", "model": "measured", "available": True, "quota_cost": 0.3,
             "quality": {"coding": 0.8}, "imputed": []},
            {"provider": "opencode-console", "model": "guessed", "available": True, "quota_cost": 0.3,
             "quality": {"coding": 0.8}, "imputed": ["coding"]},
        ]
        self.assertEqual(pool.rank("coding", "hard", matrix, CFG, shares=even_shares())[0].model, "measured")

    def test_backoff_reads_provider_reset_hint(self):
        exc = RuntimeError("HTTP 429: Free usage limit reached. Limit resets at 03:00 (in 1h 40m).")
        self.assertEqual(pool.backoff_from_error(exc), 6000)
        self.assertEqual(pool.backoff_from_error(RuntimeError("try again in 25 minutes")), 1500)
        self.assertEqual(pool.backoff_from_error(RuntimeError("opaque"), default=900), 900)


class SettingsAndChatChoiceTests(unittest.TestCase):
    def test_explicit_target_share_replaces_default_pool(self):
        s = pool.settings({"pool": {"target_share": {"openai-codex": 0.5, "opencode-go": 0.5}}})
        self.assertEqual(set(s["target_share"]), {"openai-codex", "opencode-go"})
        self.assertEqual(set(pool.settings({})["target_share"]), {"openai-codex", "anthropic", "opencode-console"})

    def _cfg(self):
        return {"min_confidence": 0.65, "decision_backends": [
            {"provider": "openrouter", "model": "typesafe/jev-1.13"},
            {"provider": "opencode-go", "model": "broken"},
            {"provider": "opencode-go", "model": "good"}]}

    def test_chat_choice_skips_openrouter_and_failing_backends(self):
        seen = []
        def chat(provider, model, messages):
            seen.append(model)
            if model == "broken":
                raise RuntimeError("down")
            return '```json\n{"choice": "b", "confidence": 0.9}\n```', {"prompt_tokens": 1}
        picked, reason = router.select_candidate_via_chat("p", {"a": "A", "b": "B"}, self._cfg(), chat, "a")
        self.assertEqual((picked, reason), ("b", "jev_model_chat"))
        self.assertEqual(seen, ["broken", "good"])

    def test_chat_choice_rejects_unknown_ids_and_low_confidence(self):
        bad = lambda p, m, msgs: ('{"choice": "zzz", "confidence": 0.99}', None)
        self.assertEqual(router.select_candidate_via_chat("p", {"a": "A", "b": "B"}, self._cfg(), bad, "a")[0], "a")
        shy = lambda p, m, msgs: ('{"choice": "b", "confidence": 0.2}', None)
        self.assertEqual(router.select_candidate_via_chat("p", {"a": "A", "b": "B"}, self._cfg(), shy, "a"),
                         ("a", "model_low_confidence"))


class JudgmentTests(unittest.TestCase):
    def test_difficulty_optional_for_older_jev(self):
        answers = {k: {"type": "choice", "choice": v, "confidence": 0.9}
                   for k, v in [("route", "subscription"), ("execution", "direct"),
                                ("workload", "coding"), ("task_relation", "new")]}
        judgment = router._judgment_from_answers(answers)
        self.assertEqual(judgment["difficulty"]["value"], "moderate")
        answers["difficulty"] = {"type": "choice", "choice": "hard", "confidence": 0.8}
        self.assertEqual(router._judgment_from_answers(answers)["difficulty"]["value"], "hard")


if __name__ == "__main__":
    unittest.main()
