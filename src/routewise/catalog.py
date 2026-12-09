#!/usr/bin/env python3
"""Live account catalogs and task-matched OpenRouter benchmark shortlists."""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request

_CACHE: dict[str, tuple[float, object]] = {}
_LOCK = threading.Lock()
TTL = 3600
LOG = logging.getLogger("routewise.catalog")

# Official benchmark endpoints are not equivalent: never compare raw scores
# across tasks or sources. The scores only rank candidates within one workload.
BENCHMARKS = {
    "coding": ("source=design-arena&task_type=coding&arena=models&category=codecategories", "elo"),
    "agentic": ("source=openrouter&benchmark_type=tau_bench_verified_airline", "accuracy"),
    "science": ("source=openrouter&benchmark_type=gpqa_diamond", "accuracy"),
    "engineering": ("source=artificial-analysis&task_type=engineering", "engineering_index"),
    "multilingual": ("source=artificial-analysis&task_type=multilingual", "multilingual_index"),
    "finance": ("source=artificial-analysis&task_type=finance-and-accounting", "finance_and_accounting_index"),
    "legal": ("source=artificial-analysis&task_type=legal", "legal_index"),
    "medical": ("source=artificial-analysis&task_type=healthcare-and-medical", "healthcare_and_medical_index"),
    "general": ("source=artificial-analysis&task_type=intelligence", "intelligence_index"),
}


def _fetch(url, key):
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + key})
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.load(response)


def cached(url, key):
    now = time.monotonic()
    with _LOCK:
        item = _CACHE.get(url)
        if item and now - item[0] < TTL:
            return item[1]
    payload = _fetch(url, key)
    with _LOCK:
        _CACHE[url] = (time.monotonic(), payload)
    return payload


def codex_models(fallback):
    """Account-scoped live model descriptions; standalone fallback."""
    now = time.monotonic()
    with _LOCK:
        item = _CACHE.get("codex:standalone")
        if item and now - item[0] < TTL:
            return item[1]
    try:
        from .codex_subscription import fetch_catalog
        models = fetch_catalog(fallback)
        with _LOCK:
            _CACHE["codex:standalone"] = (time.monotonic(), models)
        return models
    except Exception as exc:
        LOG.debug("Standalone Codex catalog unavailable: %s", exc)

    # Fallback to Hermes (optional)
    try:
        from hermes_cli.auth import resolve_codex_runtime_credentials
        from hermes_cli.codex_models import _ranked_slugs
        from agent.codex_headers import codex_account_headers
        from agent.model_metadata import fetch_codex_catalog_entries
        import hashlib
        import httpx
        
        creds = resolve_codex_runtime_credentials(read_only=True)
        identity = hashlib.sha256((creds["api_key"] + creds["base_url"]).encode()).hexdigest()
        now = time.monotonic()
        with _LOCK:
            item = _CACHE.get("codex:" + identity)
            if item and now - item[0] < TTL:
                return item[1]
        token = creds["api_key"]
        headers = {"Authorization": "Bearer " + token, **codex_account_headers(token)}
        entries, _status = fetch_codex_catalog_entries(
            lambda url: httpx.get(url, headers=headers, timeout=10), base_url=creds["base_url"])
        indexed = {entry["slug"]: entry for entry in entries if isinstance(entry, dict) and entry.get("slug")}
        models = {name: indexed[name] for name in _ranked_slugs(entries) if name in indexed}
        if not models:
            models = {fallback: {"description": "Configured fallback; live catalog unavailable"}}
        with _LOCK:
            _CACHE["codex:" + identity] = (time.monotonic(), models)
        return models
    except ImportError:
        # No Hermes available
        return {fallback: {"description": "Standalone mode: Hermes not available"}}


def price(model):
    pricing = model.get("pricing") or {}
    try:
        return float(pricing["prompt"]) * 1_000_000, float(pricing["completion"]) * 1_000_000
    except (TypeError, ValueError, KeyError):
        return float("inf"), float("inf")


def free_models(key, tools_required=False, minimum_context=0):
    """Only explicitly zero-priced text models; hourly revalidation of promotions."""
    models = cached("https://openrouter.ai/api/v1/models", key or "")["data"]
    eligible = []
    for model in models:
        name = model.get("id", "")
        if (not name or name.startswith("openrouter/")
                or model.get("name", "").startswith("Router:")):
            continue
        pricing = model.get("pricing") or {}
        try:
            from decimal import Decimal
            costs = [Decimal(str(v)) for v in pricing.values()]
            if price(model) != (0.0, 0.0) or not costs or any(v != 0 for v in costs):
                continue
        except (ValueError, TypeError, ArithmeticError):
            continue
        if "text" not in model.get("architecture", {}).get("output_modalities", []):
            continue
        if tools_required and "tools" not in model.get("supported_parameters", []):
            continue
        if (model.get("context_length") or 0) < minimum_context:
            continue
        eligible.append(model)
    return eligible


def normalize_model_key(model_id):
    """One key for every spelling of a model across catalogs and benchmarks.

    Benchmark slugs are dated (``vendor/x-20261015``) while served ids carry a
    ``:free`` suffix or a leading ``~`` router marker (``vendor/x:free``,
    ``~vendor/x:free``). Compare on the undated, suffix-free id so a measured
    score is never lost to spelling differences.
    """
    key = (model_id or "").strip()
    if key.startswith("~"):
        key = key[1:]
    if key.endswith(":free"):
        key = key[:-len(":free")]
    return re.sub(r"-\d{8}$", "", key)


def index_scores_by_key(scores):
    """Re-key raw benchmark slugs by :func:`normalize_model_key` (max wins)."""
    indexed = {}
    for slug, score in scores.items():
        key = normalize_model_key(slug)
        if key:
            indexed[key] = max(indexed.get(key, float("-inf")), float(score))
    return indexed


def score_for_model(indexed, model_id):
    """Measured score for a served id, or None when it has no published score."""
    return indexed.get(normalize_model_key(model_id))


def catalog_score(indexed, model):
    """Score lookup for a catalog row (dict carrying its served ``id``)."""
    return score_for_model(indexed, model.get("id"))


def benchmark_scores(key, workload):
    if not key:
        return {}, ""
    benchmark = BENCHMARKS.get(workload, BENCHMARKS["general"])
    scores = {}
    try:
        payload = cached("https://openrouter.ai/api/v1/benchmarks?" + benchmark[0], key)
        for entry in payload["data"]:
            score = entry.get(benchmark[1])
            slug = entry.get("model_permaslug")
            if isinstance(score, (int, float)) and slug:
                scores[slug] = max(scores.get(slug, float("-inf")), float(score))
    except Exception:
        pass
    return scores, benchmark[1]


def openrouter_models(key, workload, policy, fallback, tools_required=True):
    """Filter the *whole* account catalog, then shortlist via relevant real scores.

    Models absent from benchmark results are not assigned invented quality scores;
    inexpensive and recent unscored candidates retain an exploration slot.
    """
    if not key:
        return [], {}
    catalog = cached("https://openrouter.ai/api/v1/models/user", key)["data"]
    eligible = []
    for model in catalog:
        name = model.get("id", "")
        if not name or model.get("name", "").startswith("Router:"):
            continue  # A router's -1 price does not bound its downstream spend.
        if name.endswith(":free") and not policy.get("allow_free", False):
            continue
        if "text" not in model.get("architecture", {}).get("output_modalities", []):
            continue
        if tools_required and "tools" not in model.get("supported_parameters", []):
            continue
        if (model.get("context_length") or 0) < policy.get("minimum_context", 100000):
            continue
        prompt_cost, completion_cost = price(model)
        if prompt_cost < 0 or completion_cost < 0:
            continue
        if (prompt_cost > policy.get("max_input_usd_per_million", 1.0)
                or completion_cost > policy.get("max_output_usd_per_million", 4.0)):
            continue
        eligible.append(model)
    scores, _metric = benchmark_scores(key, workload)
    by_key = index_scores_by_key(scores)
    # Mix ranked, low-cost, recent and configured fallback slots. The model
    # decision stage chooses from this bounded set, not 400+ arbitrary strings.
    ranked = sorted((m for m in eligible if catalog_score(by_key, m) is not None),
                    key=lambda m: catalog_score(by_key, m), reverse=True)[:6]
    cheap = sorted(eligible, key=lambda m: sum(price(m)))[:3]
    new = sorted(eligible, key=lambda m: m.get("created") or 0, reverse=True)[:2]
    preferred = [m for m in eligible if m["id"] == fallback]
    return list({m["id"]: m for m in [*ranked, *cheap, *new, *preferred]}.values()), scores


_CREDIT_CACHE = {"ts": 0.0, "data": None}


def openrouter_limits(key, ttl=120, opener=None):
    """OpenRouter account credit + key spend as limit entries (read-only, fail-open).

    ``/api/v1/credits`` gives the account balance; ``/api/v1/key`` gives this key's
    spend, optional spend cap and the free-model daily request allowance."""
    if not key:
        return None
    now = time.time()
    if _CREDIT_CACHE["data"] is not None and now - _CREDIT_CACHE["ts"] < ttl:
        return _CREDIT_CACHE["data"]
    opener = opener or urllib.request.urlopen

    def get(path):
        req = urllib.request.Request("https://openrouter.ai/api/v1/" + path,
                                     headers={"Authorization": "Bearer " + key})
        with opener(req, timeout=10) as response:
            return (json.load(response) or {}).get("data") or {}

    entries = []
    try:
        credits = get("credits")
        total, used = float(credits.get("total_credits") or 0), float(credits.get("total_usage") or 0)
        if total > 0:
            entries.append({"label": "Credits", "used_percent": round(used / total * 100, 1),
                            "balance_usd": round(total - used, 4), "total_usd": round(total, 4)})
    except Exception as exc:
        LOG.debug("openrouter credits unavailable: %s", type(exc).__name__)
    try:
        info = get("key")
        limit = info.get("limit")
        if isinstance(limit, (int, float)) and limit > 0:
            entries.append({"label": "Key limit", "used_percent": round(float(info.get("usage") or 0) / limit * 100, 1),
                            "balance_usd": info.get("limit_remaining"), "reset_at": info.get("limit_reset")})
        free = info.get("free_model_daily_requests") or {}
        if isinstance(free.get("limit"), (int, float)) and free["limit"] > 0:
            entries.append({"label": "Free models (daily)", "used_percent": round(free.get("used", 0) / free["limit"] * 100, 1),
                            "detail": "%s/%s" % (free.get("used", 0), free["limit"])})
        entries.append({"label": "Key spend", "spend_usd": {
            "day": info.get("usage_daily"), "week": info.get("usage_weekly"), "month": info.get("usage_monthly")}})
    except Exception as exc:
        LOG.debug("openrouter key info unavailable: %s", type(exc).__name__)
    data = entries or None
    _CREDIT_CACHE.update(ts=now, data=data)
    return data
