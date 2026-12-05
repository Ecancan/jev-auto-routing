#!/usr/bin/env python3
"""Live account catalogs and task-matched OpenRouter benchmark shortlists."""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.parse
import urllib.request

_CACHE: dict[str, tuple[float, object]] = {}
_LOCK = threading.Lock()
TTL = 3600
LOG = logging.getLogger("jev.catalog")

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
    # First, try standalone codex_subscription's fetch_catalog
    try:
        from .codex_subscription import fetch_catalog
        models = fetch_catalog(fallback)
        if models:
            return models
    except ImportError:
        pass
    except Exception as e:
        LOG.debug("Standalone Codex catalog fetch failed: %s", e)
    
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


def openrouter_models(key, workload, policy, fallback, tools_required):
    from . import external
    return external.openrouter_models(key, workload, policy, fallback, tools_required)