#!/usr/bin/env python3
"""Build capability_matrix.json for the subscription pool.

Data sources (all real, nothing invented):
  * availability  - a tiny live call to every candidate through Hermes's own provider
                    resolver (skipped with --no-probe; then the previous matrix's flags stay)
  * quality       - OpenRouter /api/v1/benchmarks, per workload (catalog.BENCHMARKS)
  * relative cost - OpenRouter /api/v1/models pricing, used ONLY as a proxy for how much
                    subscription quota a model burns (bigger/pricier models drain plans faster)

Scores are converted to a percentile within each benchmark's whole population, so they are
comparable across workloads. A model with no published score for a workload gets an imputed
value (0.9 x its mean percentile elsewhere, or 0.40 when it has none at all) and is flagged
"imputed" in the output, so it is never presented as measured.

Run with Hermes's Python (see serve.sh):  build_matrix.py [--no-probe]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import logging
import math
import os
from pathlib import Path
import re
import sys
import time
import uuid

LOG = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from jev_router import paths  # noqa: E402

OUT_JSON = paths.matrix_json()
OUT_MD = paths.matrix_markdown()

# model id as the subscription serves it -> OpenRouter benchmark permaslug(s).
# Several slugs = take the best score among them (dated duplicates of one model).
SUBSCRIPTIONS = {
    "openai-codex": {
        "gpt-6.2-sol": ["openai/gpt-6.2-sol-20261117"],
        "gpt-6.2-astra": ["openai/gpt-6.2-astra-20261117"],
        "gpt-6.1-terra": ["openai/gpt-6.1-terra-20261026"],
        "gpt-6.1-sol": ["openai/gpt-6.1-sol-20260929"],
        "gpt-6-astra": ["openai/gpt-6-astra-20260903"],
        "gpt-6-sol": ["openai/gpt-6-sol-20260922"],
        "gpt-6-luna": ["openai/gpt-6-luna-20260922"],
        "gpt-5.6-sol": ["openai/gpt-5.6-sol-20260709"],
        "gpt-5.6-terra": ["openai/gpt-5.6-terra-20260709"],
        "gpt-5.6-luna": ["openai/gpt-5.6-luna-20260709"],
    },
    "anthropic": {
        "claude-opus-5-5": ["anthropic/claude-opus-5.5-20260921"],
        "claude-sonnet-5-5": ["anthropic/claude-sonnet-5.5-20260928"],
        "claude-sonnet-5": ["anthropic/claude-sonnet-5-20260630"],
        "claude-haiku-5-5": ["anthropic/claude-haiku-5.5-20261007"],
    },
    "opencode-console": {
        "opencode-go/claude-haiku-5-5": ["anthropic/claude-haiku-5.5-20261007"],
        "opencode-go/gpt-6-luna": ["openai/gpt-6-luna-20260922"],
        "opencode-go/gpt-5.6-luna": ["openai/gpt-5.6-luna-20260709"],
        "opencode-go/gemini-4-argon": ["google/gemini-4-argon-20261013"],
        "opencode-go/grok-4.7": ["x-ai/grok-4.7-20260916"],
        "opencode-go/glm-5.3": ["z-ai/glm-5.3-20260816", "z-ai/glm-5.3"],
        "opencode-go/glm-5.3-flash": ["z-ai/glm-5.3-flash-20260826", "z-ai/glm-5.3-flash"],
        "opencode-go/kimi-k3": ["moonshotai/kimi-k3-20260715"],
        "opencode-go/kimi-k3.1-pro": ["moonshotai/kimi-k3.1-pro-20261023"],
        "opencode-go/kimi-k2.7-code": ["moonshotai/kimi-k2.7-code-20260612"],
        "opencode-go/qwen4-max": ["qwen/qwen4-max-20261115"],
        "opencode-go/qwen3.8-max": ["qwen/qwen3.8-max-20260902", "qwen/qwen3.8-max-20260803"],
        "opencode-go/qwen3.8-flash": ["qwen/qwen3.8-flash-20260826"],
        "opencode-go/qwen3.7-plus": ["qwen/qwen3.7-plus-20260602"],
        "opencode-go/minimax-m3": ["minimax/minimax-m3-20260531"],
        "opencode-go/minimax-m3.1-flash": ["minimax/minimax-m3.1-flash-20261019"],
        "opencode-go/mimo-v2.6-pro": ["xiaomi/mimo-v2.6-pro-20260921"],
        "opencode-go/mimo-v2.6-flash": ["xiaomi/mimo-v2.6-flash-20260921"],
        "opencode-go/hy4": ["tencent/hy4-20261104"],
        "opencode-go/hy4-preview": ["tencent/hy4-preview-20260827"],
        "opencode-go/hy4-flash-free": ["tencent/hy4-flash-20261116"],
        "opencode-go/hy3": ["tencent/hy3-20260706"],
        "opencode-go/step-5-preview": ["stepfun/step-5-preview-20261008"],
        "opencode-go/beam-free": ["reflection/beam-1.0-501b-a23b-20261016"],
        "opencode-go/deepseek-v4-pro": ["deepseek/deepseek-v4-pro-20260813", "deepseek/deepseek-v4-pro-20260423"],
        "opencode-go/deepseek-v4.1-flash": ["deepseek/deepseek-v4.1-flash-20261017", "deepseek/deepseek-v4.1-flash-20260910"],
    },
}
OPENCODE_PROVIDERS = ("opencode-console", "opencode-go")


def pool_subscriptions():
    """SUBSCRIPTIONS re-keyed for this machine: the OpenCode Go rows use whichever Hermes
    provider routes.json's pool names (opencode-console via the Console plugin keeps the
    `opencode-go/` model prefix; the built-in opencode-go provider takes bare model ids)."""
    try:
        cfg = json.loads(paths.routes_file().read_text(encoding="utf-8"))
        names = [s["provider"] for s in (cfg.get("pool") or {}).get("subscriptions", [])]
    except (OSError, ValueError, KeyError, TypeError):
        names = []
    opencode = next((n for n in names if n in OPENCODE_PROVIDERS), "opencode-console")
    out = {}
    for provider, models in SUBSCRIPTIONS.items():
        if provider == "opencode-console" and opencode == "opencode-go":
            out["opencode-go"] = {m.split("/", 1)[1] if m.startswith("opencode-go/") else m: slugs
                                  for m, slugs in models.items()}
        elif names and provider not in names and provider != "opencode-console":
            continue  # subscription not part of this machine's pool
        else:
            out[provider] = models
    return out


WORKLOADS = ["coding", "agentic", "science", "engineering", "multilingual",
             "finance", "legal", "medical", "general"]


def _bootstrap():
    """Hermes's own provider stack, so live probes use the real credentials."""
    source = Path(os.environ.get("HERMES_SOURCE", str(Path.home() / ".hermes" / "hermes-agent")))
    if not source.is_dir():
        raise SystemExit("Live probes need Hermes Agent (HERMES_SOURCE); rerun with --no-probe")
    sys.path.insert(0, str(source))
    import hermes_bootstrap  # noqa: F401


def _undated(slug):
    return re.sub(r"-\d{8}$", "", slug)


def probe(provider, model):
    from agent.auxiliary_client import resolve_provider_client
    try:
        client, resolved = resolve_provider_client(provider, model=model)
        if client is None:
            return False, "no client"
        try:
            client.chat.completions.create(
                model=resolved or model, messages=[{"role": "user", "content": "Reply with exactly: OK"}],
                max_tokens=16, timeout=60,
                extra_headers={"x-opencode-session": uuid.uuid4().hex} if provider in OPENCODE_PROVIDERS else None)
            return True, ""
        finally:
            getattr(client, "close", lambda: None)()
    except Exception as exc:  # report, never raise: one bad model must not abort the build
        return False, f"{type(exc).__name__}: {str(exc)[:160]}"


def percentiles(scores):
    """slug -> percentile in [0,1] within this benchmark population (ties share a rank)."""
    values = sorted(scores.values())
    n = len(values)
    if n < 2:
        return {s: 0.5 for s in scores}
    out = {}
    for slug, v in scores.items():
        below = sum(1 for x in values if x < v)
        equal = sum(1 for x in values if x == v)
        out[slug] = (below + 0.5 * (equal - 1)) / (n - 1)
    return out


def is_free_text_model(model):
    """Fail closed on live OpenRouter monetary metadata, not relative quota cost.

    Contract: https://openrouter.ai/docs/api/api-reference/models/get-models
    Router aliases are not independently selectable models.
    """
    model_id = model.get("id")
    if not isinstance(model_id, str) or not model_id or model_id.startswith("openrouter/"):
        return False
    if "text" not in (model.get("architecture") or {}).get("output_modalities", []):
        return False
    prices = model.get("pricing") or {}
    if not {"prompt", "completion"}.issubset(prices):
        return False
    try:
        return all(not isinstance(value, bool) and math.isfinite(float(value)) and float(value) == 0
                   for value in prices.values())
    except (ValueError, TypeError, OverflowError):
        return False


def refresh_codex_models(subscriptions):
    """Never send a model ID absent from the signed-in CLI's live catalog."""
    if "openai-codex" not in subscriptions:
        return
    from jev_router.codex_subscription import fetch_catalog
    try:
        live = fetch_catalog("")
        known = subscriptions["openai-codex"]
        subscriptions["openai-codex"] = {name: known.get(name, []) for name in live if name}
    except Exception as exc:
        LOG.warning("Codex live catalog unavailable (%s); exclude stale candidates", type(exc).__name__)
        subscriptions["openai-codex"] = {}


def build(probe_live=True):
    if probe_live:
        _bootstrap()
    from jev_router import catalog, proxy
    key = proxy.openrouter_key()
    if not key:
        raise SystemExit("OpenRouter key unavailable: benchmarks cannot be fetched")

    bench = {}
    for workload in WORKLOADS:
        query, metric = catalog.BENCHMARKS[workload]
        payload = catalog._fetch("https://openrouter.ai/api/v1/benchmarks?" + query, key)
        raw = {}
        for entry in payload.get("data", []):
            score, slug = entry.get(metric), entry.get("model_permaslug")
            if isinstance(score, (int, float)) and slug:
                raw[slug] = max(raw.get(slug, float("-inf")), float(score))
        bench[workload] = {"metric": metric, "source": query, "pct": percentiles(raw), "raw": raw}

    # This invocation fetches the live catalog anew (including daily refreshes).
    # Do not infer free Go access from these prices: Console's official harness
    # docs restrict free-tier chat models to OpenCode itself (other harnesses 403).
    # https://opencode.ai/docs/console/harnesses/
    pricing = {}
    free_model_ids = set()
    for model in catalog._fetch("https://openrouter.ai/api/v1/models", key)["data"]:
        prompt_cost, completion_cost = catalog.price(model)
        if math.isfinite(prompt_cost) and prompt_cost >= 0 and completion_cost >= 0:
            # Blend weighted like an agent turn: long input, short output.
            blended = (3 * prompt_cost + completion_cost) / 4
            pricing[model["id"]] = blended
            # Mark as free if both prompt and completion costs are zero
            if is_free_text_model(model):
                free_model_ids.add(model["id"])
                pricing[model["id"]] = 0.0  # Ensure zero cost
    LOG.info("Free OpenRouter models: %d", len(free_model_ids))

    previous = {}
    if OUT_JSON.exists():
        try:
            previous = {(m["provider"], m["model"]): m for m in json.loads(OUT_JSON.read_text())["models"]}
        except (ValueError, KeyError):
            previous = {}

    subscriptions = pool_subscriptions()
    refresh_codex_models(subscriptions)
    # Add free OpenRouter models to the matrix so they can be ranked
    if free_model_ids:
        openrouter_dict = subscriptions.setdefault("openrouter", {})
        for model_id in free_model_ids:
            openrouter_dict[model_id] = [model_id]
        LOG.info("Added %d free OpenRouter models to matrix", len(free_model_ids))
    jobs = [(p, m) for p, models in subscriptions.items() for m in models]
    if probe_live:
        with cf.ThreadPoolExecutor(6) as ex:
            availability = dict(zip(jobs, ex.map(lambda j: probe(*j), jobs)))
    else:
        availability = {j: (previous.get(j, {}).get("available", True), previous.get(j, {}).get("probe_error", ""))
                        for j in jobs}

    rows = []
    for provider, model in jobs:
        slugs = subscriptions[provider][model]
        measured = {}
        for workload in WORKLOADS:
            # Benchmark slugs are dated and suffix-free (`vendor/x-20261015`);
            # served ids may carry `:free`/`~` (`vendor/x:free`). Match on the
            # shared normalized key or measured free models score as flat 0.40.
            pct_by_key = {catalog.normalize_model_key(slug): pct
                          for slug, pct in bench[workload]["pct"].items()}
            hits = [pct_by_key[catalog.normalize_model_key(s)] for s in slugs
                    if catalog.normalize_model_key(s) in pct_by_key]
            if hits:
                measured[workload] = max(hits)
        mean = sum(measured.values()) / len(measured) if measured else None
        quality, imputed = {}, []
        for workload in WORKLOADS:
            if workload in measured:
                quality[workload] = round(measured[workload], 3)
            else:
                quality[workload] = round(0.9 * mean, 3) if mean is not None else 0.40
                imputed.append(workload)
        price = next((pricing[_undated(s)] for s in slugs if _undated(s) in pricing), None)
        ok, err = availability[(provider, model)]
        rows.append({"provider": provider, "model": model, "available": bool(ok), "probe_error": err,
                     "benchmark_slugs": slugs, "quality": quality, "imputed": imputed,
                     "blended_usd_per_m": round(price, 4) if price is not None else None})

    # Relative quota cost in [0,1] on a log scale across the pool; unknown price -> median.
    known = sorted(r["blended_usd_per_m"] for r in rows if r["blended_usd_per_m"])
    lo, hi = (math.log(known[0]), math.log(known[-1])) if known else (0.0, 1.0)
    median = known[len(known) // 2] if known else None
    for r in rows:
        # Monetary free status is provider-specific; benchmark aliases do not
        # establish Go entitlement or a free endpoint. Go always keeps its guard.
        is_free = r["provider"] == "openrouter" and r["model"] in free_model_ids
        r["free"] = is_free
        if is_free:
            r["quota_cost"] = 0.0
            r["cost_imputed"] = False
        else:
            price = r["blended_usd_per_m"] or median
            r["quota_cost"] = round((math.log(price) - lo) / (hi - lo), 3) if price and hi > lo else 0.5
            r["cost_imputed"] = r["blended_usd_per_m"] is None

    matrix = {"generated_at": int(time.time()), "workloads": WORKLOADS,
              "benchmarks": {w: {"metric": b["metric"], "source": b["source"], "population": len(b["raw"])}
                             for w, b in bench.items()},
              "models": rows}
    paths.ensure_var_dir()
    OUT_JSON.write_text(json.dumps(matrix, indent=1) + "\n")
    OUT_MD.write_text(render_md(matrix))
    return matrix


def render_md(matrix):
    lines = ["# Capability matrix", "",
             f"Generated {time.strftime('%Y-%m-%d %H:%M', time.localtime(matrix['generated_at']))}. "
             "Quality = percentile within each OpenRouter benchmark population (1.00 = best). "
             "`*` = no published score, imputed. Cost = relative quota burn (0 cheap .. 1 expensive).", "",
             "| Sub | Model | OK | " + " | ".join(matrix["workloads"]) + " | Cost |",
             "|---|---|---|" + "---|" * len(matrix["workloads"]) + "---|"]
    short = {"openai-codex": "Codex", "anthropic": "Claude", "opencode-console": "OpenCode", "opencode-go": "OpenCode", "openrouter": "OpenRouter"}
    for r in sorted(matrix["models"], key=lambda r: (r["provider"], -r["quality"]["general"])):
        cells = [f"{r['quality'][w]:.2f}{'*' if w in r['imputed'] else ''}" for w in matrix["workloads"]]
        lines.append(f"| {short[r['provider']]} | {r['model']} | {'✅' if r['available'] else '❌'} | "
                     + " | ".join(cells) + f" | {r['quota_cost']:.2f}{'*' if r['cost_imputed'] else ''} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-probe", action="store_true", help="skip live availability calls")
    args = parser.parse_args()
    result = build(probe_live=not args.no_probe)
    ok = sum(1 for r in result["models"] if r["available"])
    print(f"wrote {OUT_JSON} ({ok}/{len(result['models'])} available) and {OUT_MD}")
