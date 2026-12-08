"""Free OpenRouter models must receive their *measured* benchmark quality.

Regression: build_matrix keyed free-model benchmark lookup on the raw model id
(``vendor/x:free``) while OpenRouter benchmark slugs are dated and suffix-free
(``vendor/x-20261015``). Nothing matched, so every free model fell back to the
flat 0.40 imputed score and Jev could not tell Gemma from Tinsel statically.
"""
import pytest

from jev_router import catalog


def _free_model(model_id, **extra):
    row = {
        "id": model_id,
        "name": model_id,
        "pricing": {"prompt": "0", "completion": "0"},
        "architecture": {"output_modalities": ["text"]},
        "supported_parameters": ["tools"],
        "context_length": 262144,
    }
    row.update(extra)
    return row


def test_normalize_model_key_strips_free_suffix_router_tilde_and_date():
    assert catalog.normalize_model_key("google/gemma-4-31b-it:free") == "google/gemma-4-31b-it"
    assert catalog.normalize_model_key("~recursive/flint-latest:free") == "recursive/flint-latest"
    assert catalog.normalize_model_key("nvidia/nemotron-3.5-super-vl-20261015") == "nvidia/nemotron-3.5-super-vl"
    assert catalog.normalize_model_key("google/gemma-4-31b-it-20260402") == "google/gemma-4-31b-it"
    assert catalog.normalize_model_key("stealth/tinsel-alpha") == "stealth/tinsel-alpha"
    assert catalog.normalize_model_key("") == ""


def test_score_lookup_matches_free_ids_and_dated_slugs():
    scores = {
        "google/gemma-4-31b-it-20260402": 0.80,
        "nvidia/nemotron-3.5-super-vl-20261015": 0.72,
        "liquid/lfm-3-1.7b-20261106": 0.30,
    }
    by_key = catalog.index_scores_by_key(scores)
    assert catalog.score_for_model(by_key, "google/gemma-4-31b-it:free") == pytest.approx(0.80)
    assert catalog.score_for_model(by_key, "nvidia/nemotron-3.5-super-vl:free") == pytest.approx(0.72)
    # Unmeasured free model stays unscored (None), never an invented 0.40 here.
    assert catalog.score_for_model(by_key, "stealth/tinsel-alpha") is None


def test_free_fallback_ranks_measured_free_models_by_workload_score(monkeypatch):
    from jev_router import proxy

    gemma = _free_model("google/gemma-4-31b-it:free", created=100)
    nemotron = _free_model("nvidia/nemotron-3.5-super-vl:free", created=200)
    tinsel = _free_model("stealth/tinsel-alpha", created=300)
    scores = {
        "google/gemma-4-31b-it-20260402": 0.765,
        "nvidia/nemotron-3.5-super-vl-20261015": 0.729,
    }
    seen = {}

    def fake_select_candidate(prompt, choices, cfg, key, fallback_id, usage_sink=None):
        seen["choices"] = choices
        seen["fallback_id"] = fallback_id
        return "bogus-choice-id", "test_reason"  # force deterministic head fallback

    monkeypatch.setattr(catalog, "free_models", lambda key, tools=False, ctx=0: [tinsel, nemotron, gemma])
    monkeypatch.setattr(catalog, "benchmark_scores", lambda key, workload: (scores, "accuracy"))
    monkeypatch.setattr(proxy.router, "select_candidate", fake_select_candidate)

    decision = proxy.free_fallback(
        {"messages": [{"role": "user", "content": "plan the migration"}], "tools": [{"type": "function"}]},
        {"workload": "agentic"},
        {},
        "key",
    )

    # Head of the desc-sorted list is the measured best for this workload (Gemma
    # agentic 0.765), not the newest/unmeasured model.
    assert decision["model"] == "google/gemma-4-31b-it:free"
    assert decision["free_only"] is True
    assert decision["free_remaining"][0] == "nvidia/nemotron-3.5-super-vl:free"
    assert "stealth/tinsel-alpha" in decision["free_remaining"]
    # Jev sees the measured score and the benchmark name per candidate.
    gemma_choice = seen["choices"]["google/gemma-4-31b-it:free"]
    assert "0.765" in gemma_choice and "accuracy" in gemma_choice
