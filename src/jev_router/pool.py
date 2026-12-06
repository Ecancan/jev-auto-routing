"""Subscription-pool model selection: capability x quota cost x subscription balance.

Pure scoring logic; every external input (matrix, ledger usage, real limit windows, health)
is passed in, so tests need no network and the proxy owns all I/O.

Per user prompt:
  1. Jev classifies workload + difficulty (router.resolve).
  2. rank() scores every available (subscription, model) pair:
        score = quality[workload]
              - cost_weight[difficulty] * quota_cost        (spare quota on easy prompts)
              - share_penalty(subscription)                 (recent use above the target share)
              - limit_penalty(subscription)                 (real limit windows / burn rate)
              - recency_penalty(model)                      (avoid always picking one model)
     Exhausted or cooling-down subscriptions are excluded outright.
  3. shortlist() keeps a diverse top-N (<= per_subscription each) for Jev to choose from;
     the router's #1 is used when Jev is unavailable or not confident.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import time

DEFAULTS = {
    "target_share": {"openai-codex": 1 / 3, "anthropic": 1 / 3, "opencode-console": 1 / 3},
    "cost_weight": {"simple": 0.35, "moderate": 0.15, "hard": 0.03},
    "share_alpha": 0.6,          # penalty per unit of share above target
    "share_prior_tokens": 20000,  # smoothing so a cold ledger does not swing wildly
    "limit_used_soft": 0.6,      # real window utilisation where the penalty starts
    "limit_used_hard": 0.95,     # at/above this the subscription is excluded
    "limit_alpha": 0.8,
    "pace_alpha": 0.15,          # penalty per unit of burn rate above "on pace"
    "recency_window": 8,
    "recency_penalty": 0.03,
    "imputed_penalty": 0.05,     # prefer a measured score over an imputed one of equal value
    "shortlist_size": 5,
    "per_subscription": 2,
}
WINDOW_SECONDS = {"session": 5 * 3600, "current session": 5 * 3600, "5h": 5 * 3600,
                  "rolling window": 5 * 3600, "weekly": 7 * 86400, "current week": 7 * 86400,
                  "monthly": 30 * 86400}
LABELS = {"openai-codex": "OpenAI Codex", "anthropic": "Claude", "opencode-console": "OpenCode Go",
          "opencode-go": "OpenCode Go"}

_RECENT: deque = deque(maxlen=32)


def settings(cfg):
    user = cfg.get("pool") or {}
    merged = {**DEFAULTS, **user}
    # target_share names THIS machine's pool, so it replaces the default trio outright;
    # cost_weight is a partial override of the defaults.
    merged["target_share"] = dict(user.get("target_share") or DEFAULTS["target_share"])
    merged["cost_weight"] = {**DEFAULTS["cost_weight"], **(user.get("cost_weight") or {})}
    return merged


def load_matrix(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [m for m in data["models"]]


@dataclass
class Candidate:
    provider: str
    model: str
    score: float
    quality: float
    quota_cost: float
    breakdown: dict = field(default_factory=dict)

    def as_dict(self):
        return {"provider": self.provider, "model": self.model, "score": round(self.score, 3)}


# ---------------------------------------------------------------- usage pressure

def usage_shares(rows, matrix, now, windows=(5 * 3600, 24 * 3600), prior=20000, providers=None):
    """rows: iterable of (ts, provider, model, input_tokens, output_tokens) for completed inference.

    Usage is weighted by each model's quota_cost so an Opus call counts more than a Haiku call.
    Returns {window_seconds: {provider: share}} over the pool providers."""
    cost = {(m["provider"], m["model"]): m.get("quota_cost", 0.5) for m in matrix}
    providers = list(providers or {m["provider"] for m in matrix})
    out = {}
    for window in windows:
        used = {p: float(prior) for p in providers}
        for ts, provider, model, tin, tout in rows:
            if provider in used and ts >= now - window:
                weight = 0.25 + cost.get((provider, model), 0.5)
                used[provider] += ((tin or 0) + 4 * (tout or 0)) * weight
        total = sum(used.values()) or 1.0
        out[window] = {p: used[p] / total for p in providers}
    return out


def window_pressure(windows, now):
    """Real limit windows -> (max_used_fraction, max_pace). pace > 1 = burning faster than the
    window refills; e.g. 50 % used after 20 % of the week is pace 2.5."""
    max_used, max_pace = 0.0, 0.0
    for w in windows or ():
        used = w.get("used_percent")
        if used is None:
            continue
        used = max(0.0, min(1.0, float(used) / 100.0))
        max_used = max(max_used, used)
        length = WINDOW_SECONDS.get(str(w.get("label", "")).strip().lower())
        reset_at = w.get("reset_at")
        if length and reset_at:
            remaining = max(0.0, float(reset_at) - now)
            elapsed = max(0.1, min(1.0, 1.0 - remaining / length))
            max_pace = max(max_pace, used / elapsed)
    return max_used, max_pace


# ---------------------------------------------------------------- ranking

def rank(workload, difficulty, matrix, cfg, *, shares=None, limits=None, available=None, now=None):
    """Return every eligible Candidate, best first.

    shares:    {window: {provider: share}} from usage_shares()
    limits:    {provider: [window dicts with used_percent / label / reset_at epoch]}
    available: callable(provider) -> bool  (health/cooldown); default: all available
    """
    s = settings(cfg)
    now = time.time() if now is None else now
    pool = set(s["target_share"])
    difficulty = difficulty if difficulty in s["cost_weight"] else "moderate"
    cost_weight = s["cost_weight"][difficulty]
    available = available or (lambda _p: True)
    shares = shares or {}
    limits = limits or {}
    recent = list(_RECENT)[-s["recency_window"]:]

    # Build a lookup of which models are free (quota_cost < 0.2)
    free_models = {}
    for row in matrix:
        quota_cost = float(row.get("quota_cost", 0.5))
        if quota_cost < 0.2:  # FREE_MODEL_THRESHOLD
            free_models[(row["provider"], row["model"])] = True

    share_pen, limit_pen, excluded = {}, {}, set()
    for provider in pool:
        overs = [max(0.0, by_p.get(provider, 0.0) - s["target_share"][provider]) for by_p in shares.values()]
        share_pen[provider] = s["share_alpha"] * (sum(overs) / len(overs) if overs else 0.0)
        used, pace = window_pressure(limits.get(provider), now)
        
        # Check if this provider has ANY free models
        has_free_models = any((provider, model) in free_models 
                              for model in [row["model"] for row in matrix if row["provider"] == provider])
        
        # Don't exclude providers that have free models, even if limits are exhausted
        # Free models should always be available as last resort
        if used >= s["limit_used_hard"] and not has_free_models:
            excluded.add(provider)
            
        # Free models shouldn't be penalized by limits
        if has_free_models:
            limit_pen[provider] = 0.0
        else:
            limit_pen[provider] = (s["limit_alpha"] * max(0.0, used - s["limit_used_soft"])
                                   + s["pace_alpha"] * max(0.0, min(pace, 3.0) - 1.0))
        if not available(provider):
            excluded.add(provider)


    ranked = []
    for row in matrix:
        provider = row["provider"]
        if provider not in pool or provider in excluded or not row.get("available", True):
            continue
        quality = float(row["quality"].get(workload, row["quality"].get("general", 0.4)))
        quota_cost = float(row.get("quota_cost", 0.5))
        recency = s["recency_penalty"] * sum(1 for m in recent if m == (provider, row["model"]))
        uncertain = s["imputed_penalty"] if workload in (row.get("imputed") or ()) else 0.0
        parts = {"quality": quality, "cost": -cost_weight * quota_cost, "share": -share_pen[provider],
                 "limit": -limit_pen[provider], "recency": -recency, "imputed": -uncertain}
        ranked.append(Candidate(provider, row["model"], sum(parts.values()), quality, quota_cost,
                                {k: round(v, 3) for k, v in parts.items()}))
    ranked.sort(key=lambda c: c.score, reverse=True)
    return ranked


def shortlist(ranked, cfg):
    s = settings(cfg)
    picked, per = [], {}
    for cand in ranked:
        if per.get(cand.provider, 0) >= s["per_subscription"]:
            continue
        picked.append(cand)
        per[cand.provider] = per.get(cand.provider, 0) + 1
        if len(picked) >= s["shortlist_size"]:
            break
    return picked


def describe(cand, workload, shares):
    share = (shares or {}).get(24 * 3600, {}).get(cand.provider)
    load = f"; {LABELS.get(cand.provider, cand.provider)} share of last 24h use {share:.0%}" if share is not None else ""
    return (f"{LABELS.get(cand.provider, cand.provider)} subscription; {workload} benchmark percentile "
            f"{cand.quality:.2f}; relative quota cost {cand.quota_cost:.2f}{load}; router score {cand.score:.2f}")


def remember(provider, model):
    _RECENT.append((provider, model))


# ---------------------------------------------------------------- failure backoff

_IN_HM = re.compile(r"in\s+(\d+)\s*h(?:ours?)?\s*(\d+)\s*m", re.I)
_IN_H = re.compile(r"in\s+(\d+)\s*h(?:ours?)?\b", re.I)
_IN_M = re.compile(r"in\s+(\d+)\s*m(?:in(?:ute)?s?)?\b", re.I)


def backoff_from_error(exc, default=900):
    """Seconds to bench a credential after a quota error, using the provider's own reset hint
    ("Limit resets at 03:00 (in 1h 40m)") or a Retry-After header when present."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or {}
    try:
        retry_after = headers.get("retry-after") if hasattr(headers, "get") else None
        if retry_after and str(retry_after).strip().isdigit():
            return max(60, int(retry_after))
    except (TypeError, ValueError):
        pass
    text = str(exc)
    m = _IN_HM.search(text)
    if m:
        return max(60, int(m.group(1)) * 3600 + int(m.group(2)) * 60)
    m = _IN_H.search(text)
    if m:
        return max(60, int(m.group(1)) * 3600)
    m = _IN_M.search(text)
    if m:
        return max(60, int(m.group(1)) * 60)
    return default
