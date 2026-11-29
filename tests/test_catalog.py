import io
import json
import unittest
from unittest.mock import patch

from jev_router import catalog, proxy, router


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = router.read_config()

    def test_jev_must_return_catalog_id_and_sufficient_confidence(self):
        choices = {"openai/gpt": "score=70", "deepseek/v3": "score=65"}
        def opener(selected, confidence):
            def call(_request, timeout):
                return io.BytesIO(json.dumps({"answers": {"model": {"type": "choice", "choice": selected,
                                                                         "confidence": confidence}}}).encode())
            return call
        self.assertEqual(router.select_candidate("hard task", choices, self.cfg, "key", "deepseek/v3",
                                                 opener=opener("openai/gpt", 0.9))[0], "openai/gpt")
        self.assertEqual(router.select_candidate("task", choices, self.cfg, "key", "deepseek/v3",
                                                 opener=opener("unknown", 0.9))[0], "deepseek/v3")
        self.assertEqual(router.select_candidate("task", choices, self.cfg, "key", "deepseek/v3",
                                                 opener=opener("openai/gpt", 0.1))[0], "deepseek/v3")

    def test_account_catalog_filters_price_tools_and_context(self):
        def model(name, input_cost, output_cost, tools=True, context=131072, created=1):
            return {"id": name, "pricing": {"prompt": str(input_cost / 1e6),
                                                "completion": str(output_cost / 1e6)},
                    "supported_parameters": ["tools"] if tools else [],
                    "architecture": {"output_modalities": ["text"]},
                    "context_length": context, "created": created}
        data = [model("cheap/new", .2, .4, created=10),
                model("scored/strong", .5, 1), model("expensive/no", 10, 30),
                model("short/no", .1, .2, context=8000), model("no-tools/no", .1, .2, tools=False)]
        with patch.object(catalog, "cached", return_value={"data": data}), \
             patch.object(catalog, "benchmark_scores", return_value=({"scored/strong": 72}, "engineering_index")):
            found, scores = catalog.openrouter_models("key", "engineering", self.cfg["model_selection"]["budget"], "scored/strong")
        self.assertEqual({m["id"] for m in found}, {"cheap/new", "scored/strong"})
        self.assertEqual(scores["scored/strong"], 72)

    def test_subscription_jev_chooses_live_model_not_fixed_route(self):
        decision = {"route": "subscription", "provider": "openai-codex", "model": "gpt-5.6-sol",
                    "workload": "coding"}
        with patch.object(catalog, "codex_models", return_value={"gpt-6.2-sol": {"description": "Fast coding"}, "gpt-5.6-sol": {"description": "Everyday"}}), \
             patch.object(catalog, "benchmark_scores", return_value=({}, "elo")), \
             patch.object(router, "select_candidate", return_value=("gpt-6.2-sol", "jev_model")) as choose:
            selected, reason = proxy.select_upstream("code review", decision, self.cfg, "key", True)
        self.assertEqual((selected, reason), ("gpt-6.2-sol", "jev_model"))
        self.assertEqual(set(choose.call_args.args[1]), {"gpt-6.2-sol", "gpt-5.6-sol"})


if __name__ == "__main__":
    unittest.main()
