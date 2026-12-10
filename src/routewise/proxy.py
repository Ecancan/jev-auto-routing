#!/usr/bin/env python3
"""Loopback-only OpenAI Chat Completions provider for Hermes and OpenCode.

The visible model stays `auto`; Jev selects an upstream per user turn. Codex
OAuth is used by Hermes in this process, never exported to a client.
"""
from __future__ import annotations

import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import logging
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import sqlite3
import threading

from . import auth_health, catalog, claude_worker, clients, ledger, management, matrix_refresh, paths, pool, router
from .evolution import live as evolution_live

LOG = logging.getLogger("routewise.proxy")
MAX_REQUEST = 16 * 1024 * 1024
HOST = "127.0.0.1"
PORT = 8766
# Statuses that mean "this credential is exhausted/broken right now", not a
# transient network blip: skip it until its cooldown, don't just error out.
QUOTA_STATUS_CODES = {401, 402, 403, 429}
# Hermes reaches OpenCode Go either through the OpenCode Console plugin (OAuth) or the built-in
# opencode-go provider (API key); both front the same gateway and need x-opencode-session.
OPENCODE_PROVIDERS = frozenset({"opencode-console", "opencode-go"})

# Static serving for the React dashboard build (`dashboard_dir()`). Only these
# extensions are ever sent back; anything else under /dashboard/ 404s, same as
# a traversal attempt or a path outside the build directory.
DASHBOARD_MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json",
}
# The legacy single-file dashboard has inline <script>/<style> blocks, so it
# keeps the looser policy it always shipped with. The React build is pure
# external files, so script-src drops 'unsafe-inline' entirely. style-src
# keeps 'unsafe-inline' only because one component (the model-breakdown bar
# chart) sets a computed `style={{ width }}` attribute at runtime; every
# other style is an external stylesheet. default-src 'none' already denies
# object-src/etc. by the CSP fetch-directive fallback, so those aren't
# repeated here.
LEGACY_DASHBOARD_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
REACT_DASHBOARD_CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                       "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
                       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def _exc_attr(exc, name):
    """getattr(exc, name, None) that also survives Python 3.9, where a missing
    attribute on a body-less HTTPError raises KeyError, not AttributeError."""
    try:
        return getattr(exc, name, None)
    except KeyError:
        return None


def _status_code(exc):
    for attr in ("status_code", "code"):
        value = _exc_attr(exc, attr)
        if isinstance(value, int):
            return value
    response = _exc_attr(exc, "response")
    value = getattr(response, "status_code", None) if response is not None else None
    return value if isinstance(value, int) else None

def error_class(exc):
    """Coarse reliability bucket for a failed upstream call (never message text).

    quota/auth/timeout/connection are availability problems, not answer quality."""
    code = _status_code(exc)
    name = type(exc).__name__.lower()
    if code in (402, 429) or "ratelimit" in name or "quota" in name:
        return "quota"
    if code in (401, 403) or "auth" in name or "permission" in name:
        return "auth"
    if isinstance(exc, TimeoutError) or "timeout" in name:
        return "timeout"
    if isinstance(code, int):
        return "upstream_5xx" if code >= 500 else "upstream_http"
    if isinstance(exc, (urllib.error.URLError, ConnectionError)) or "connection" in name:
        return "connection"
    return "internal"


_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]+|[A-Za-z0-9_\-]{40,})")


def scrub(text, limit=1000):
    """One-line, secret-scrubbed, bounded text for the local ledger/dashboard."""
    text = " ".join(str(text or "").split())
    return _SECRET_RE.sub("[redacted]", text)[:limit]


def error_detail(exc, failover_to=None):
    """Human-readable failure detail for the Activity view.

    Exception type, HTTP-like status and the exception's own message (plus an
    upstream JSON error message when the HTTP error carries one), scrubbed of
    anything token-shaped. Prompt/completion text is never part of it."""
    code = _status_code(exc)
    text = type(exc).__name__ + (" (HTTP %s)" % code if code else "")
    message = _exc_attr(exc, "detail") or str(exc)
    if isinstance(exc, urllib.error.HTTPError):
        try:
            raw = exc.read(2000).decode("utf-8", "replace")
            upstream = json.loads(raw).get("error") if raw.strip().startswith("{") else None
            upstream = upstream.get("message") if isinstance(upstream, dict) else upstream
            if upstream:
                message = "%s; upstream: %s" % (message, upstream)
        except Exception:  # detail is best effort
            pass
    if message and message != "None":
        text += ": " + message
    if failover_to:
        text += " -> failed over to " + failover_to
    return scrub(text)


def redact_details(handler, data, key):
    """Activity/stats are public reads; failure messages (stderr tails, upstream
    error text) are operator diagnostics, shown to signed-in users only."""
    visible = management.authorized(handler)
    data["details_visible"] = visible
    if not visible:
        for event in data.get(key) or ():
            if event.get("error_detail"):
                event["error_detail"] = ""
    return data


def _elapsed_ms(started):
    return int((time.monotonic() - started) * 1000)


def live_observe(sid, messages, cfg):
    """Label the session's previous answer from this request's new user message (if any)."""
    if not evolution_live.enabled(cfg):
        return None
    try:
        last_user = next((user_text(m) for m in reversed(messages) if m.get("role") == "user"), "")
        signal = messages[-1].get("role") == "user" and bool(last_user.strip()) and is_failure_signal(last_user)
        return evolution_live.observe_request(sid, messages, failure_signal=signal)
    except Exception as exc:  # evaluation must never block a reply
        LOG.warning("live evaluation unavailable: %s", type(exc).__name__)
        return None


def live_delivered(sid, ctx, provider, model, workload, latency_ms):
    if not ctx:
        return
    try:
        evolution_live.turn_delivered(sid, ctx, provider=provider, model=model, workload=workload,
                                      latency_ms=latency_ms)
    except Exception as exc:
        LOG.warning("live evaluation unavailable: %s", type(exc).__name__)


def record_event(*args, **kwargs):
    """Telemetry must never prevent a model reply."""
    kwargs.setdefault("client", clients.current())
    try:
        # args: session, kind, provider, model, workload, status, reason, model_reason, route, usage, cost_basis
        ledger.record(*args, **kwargs)
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        LOG.warning("usage ledger unavailable: %s", type(exc).__name__)


def openrouter_key():
    if management.STORE.exists():
        return management.stored_key()  # Empty store is an explicit runtime disconnect.
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        try:
            # Backward-compatible runtime lookup through Hermes's public resolver,
            # not direct reads/copies of its protected .env or auth store.
            from hermes_cli.auth import resolve_api_key_provider_credentials
            key = resolve_api_key_provider_credentials("openrouter").get("api_key") or ""
        except Exception:
            pass
    if not key:
        # Some Hermes versions route OpenRouter through the custom-provider
        # path rather than the API-key resolver above; fall back to reading
        # the same .env Hermes itself loads (never copied elsewhere).
        env_file = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))) / ".env"
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line.startswith("OPENROUTER_API_KEY="):
                    key = line.partition("=")[2].strip().strip('"').strip("'")
                    break
    return key


def user_text(message):
    content = message.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content
                         if isinstance(part, dict) and isinstance(part.get("text"), str))
    return ""


# Kullanıcının mevcut model/yanıt hakkında başarısızlık bildirdiği mesaj türleri.
# Aynı task içinde olsa bile bu sinyal gelirse Jev modeli yeniden karar verebilir;
# 3 sinyalda boughten ücretsiz modele düşülür (abonelik kotası korunur).
FAILURE_SIGNALS = (
    # Türkçe
    "yapamıyorsun", "yapamadın", "yapamıyor", "olmadı", "olmuyor",
    "çalışmadı", "çalışmıyor", "işlemedi", "işlemiyor", "hata verdi",
    "hata veriyor", "bozuk", "bozuldu", "yapılmadı", "hatalı",
    # İngilizce
    "you can't", "you cannot", "cant", "cannot", "didn't work", "didnt work",
    "doesn't work", "doesnt work", "not working", "stopped working",
    "no longer working", "still not working", "this doesn't work",
    "it doesn't work", "it didn't work", "does not work", "failed",
    "failure", "broken", "broke", "not functioning",
    "doesn't function", "does not function", "it's broken", "its broken",
)


def is_failure_signal(text: str) -> bool:
    """True when the user reports the current model/answer doesn't work."""
    lowered = text.lower()
    return any(signal in lowered for signal in FAILURE_SIGNALS)


def session_key(body, headers):
    explicit = headers.get("X-Routewise-Session", "") or headers.get("X-Jev-Session", "")
    if explicit:
        return explicit[:200]
    # Stable across tool calls and follow-ups, without reading a harness's DB.
    messages = body["messages"]
    first = next((user_text(m) for m in messages if m.get("role") == "user"), "")
    return hashlib.sha256(first.encode()).hexdigest()


def select_upstream(prompt, decision, cfg, key, tools_required, usage_sink=None):
    """Discover eligible models, then ask Jev to choose a validated ID."""
    route = cfg["routes"][decision["route"]]
    if decision["route"] == "subscription" and isinstance(route, list):
        route = next((c for c in route if c["provider"] == decision["provider"]), route[0])
    fallback = route["model"]
    workload = decision.get("workload", "general")
    if decision["provider"] == "openai-codex":
        try:
            models = catalog.codex_models(fallback)
        except (OSError, KeyError, ValueError, RuntimeError, ImportError):
            models = {fallback: {"description": "Configured fallback"}}
        scores, metric = catalog.benchmark_scores(key, workload) if key else ({}, "")
        by_key = catalog.index_scores_by_key(scores)
        choices = {name: (str(info.get("description") or "OAuth model")[:140] + "; " +
                          (f"{metric}={catalog.score_for_model(by_key, 'openai/' + name):g}"
                           if catalog.score_for_model(by_key, 'openai/' + name) is not None
                           else "no comparable published score"))
                   for name, info in models.items()}
    elif decision["provider"] == "openrouter":
        policy = cfg.get("model_selection", {}).get(decision["route"], {})
        models, scores = catalog.openrouter_models(key, workload, policy, fallback, tools_required)
        if not models:
            raise RuntimeError("No eligible OpenRouter models under cost/context/tool limits")
        metric = catalog.BENCHMARKS.get(workload, catalog.BENCHMARKS["general"])[1]
        by_key = catalog.index_scores_by_key(scores)
        choices = {}
        for model in models:
            input_cost, output_cost = catalog.price(model)
            measured = catalog.catalog_score(by_key, model)
            score = f"{metric}={measured:g}" if measured is not None else "no comparable published score"
            choices[model["id"]] = (f"{score}; ${input_cost:g}/${output_cost:g} per million input/output tokens; "
                                    f"context {model['context_length']} tokens")
    else:
        # Other subscription credentials (e.g. a native Anthropic or
        # OpenCode OAuth/API-key client) expose exactly the one model their
        # plan grants; there is no catalog of alternates to pick among.
        return fallback, "fixed_subscription_model"
    return router.select_candidate(prompt, choices, cfg, key, fallback, usage_sink=usage_sink)


def _opencode_extra_headers(provider, seed=None):
    """OpenCode Go rejects requests without x-opencode-session (400 MissingSessionID)."""
    if provider not in OPENCODE_PROVIDERS:
        return None
    sid = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32] if seed else uuid.uuid4().hex
    return {"x-opencode-session": sid}


# ---------------------------------------------------------------- subscription pool

POOL_INSTRUCTIONS = (
    "Choose one model from this pre-ranked shortlist for this exact task. Balance (1) solving it reliably and "
    "(2) preserving flat-rate subscription quota: when quality is comparable prefer the cheaper model and the "
    "subscription with the lower recent share. The first option is the router's recommendation; choose another "
    "only for a clear task-specific reason. Do not invent benchmarks.")
_LIMIT_CACHE = {"ts": 0.0, "data": {}, "key": None}
_MATRIX_CACHE = {"mtime": None, "rows": []}


def pool_mode(cfg):
    return (cfg or {}).get("routing_mode") == "subscription_pool"


def pool_credential(cfg, provider):
    """Name the credential as `hermes auth list` / auth_health know it."""
    for entry in (cfg.get("pool") or {}).get("subscriptions", []):
        if entry.get("provider") == provider:
            return entry.get("credential", provider)
    subs = cfg["routes"]["subscription"]
    for entry in subs if isinstance(subs, list) else [subs]:
        if entry.get("provider") == provider:
            return entry.get("credential", provider)
    return provider


CLAUDE_POOL_PROVIDER = "anthropic"


def claude_worker_ready(cfg):
    """True when the unmodified Claude Code binary can serve Claude rows."""
    wcfg = claude_worker.config(cfg)
    return bool(wcfg.get("enabled")) and claude_worker.binary_path(wcfg) is not None


def anthropic_direct(cfg):
    """Opt-in: send Claude rows to the direct `anthropic` transport instead of
    the Claude Code worker. Off by default; the dashboard toggles it."""
    return (cfg or {}).get("anthropic_direct") is True


class ClaudeRouteDisabled(RuntimeError):
    """No Claude transport is switched on for this request."""


def claude_pool_ok(cfg, decision, tools_required):
    """May an `anthropic` pool row be chosen for this prompt?

    With `anthropic_direct` on, Claude rows use the direct transport. Otherwise
    Routewise never relays Claude subscription credentials (claude_subscription
    fails closed), so a Claude row is only usable through the Claude Code
    worker. The worker answers with text and runs its own tools on this host,
    so a harness request that carries tool schemas only goes to Claude when
    the worker policy (workloads / min_difficulty) would delegate it anyway, or
    when `claude_worker.pool_with_tools` is set."""
    if anthropic_direct(cfg):
        return True
    if not claude_worker_ready(cfg):
        return False
    if not tools_required or claude_worker.config(cfg).get("pool_with_tools"):
        return True
    return claude_worker.wants(cfg, {**decision, "route": "subscription", "provider": CLAUDE_POOL_PROVIDER})


def via_worker(entry, cfg=None):
    """Map an `anthropic` candidate onto the Claude Code worker transport
    (left as is when `anthropic_direct` is switched on)."""
    if anthropic_direct(cfg):
        return entry
    if isinstance(entry, dict) and entry.get("provider") == CLAUDE_POOL_PROVIDER:
        return {**entry, "provider": claude_worker.PROVIDER}
    return entry


def pool_provider(provider):
    """Ledger provider -> pool subscription it consumes (Claude Code is the Claude plan)."""
    return CLAUDE_POOL_PROVIDER if provider == claude_worker.PROVIDER else provider


def matrix_path(cfg):
    override = (cfg.get("pool") or {}).get("matrix")
    return Path(override) if override and os.path.isabs(override) else paths.matrix_json()


def matrix_rows(cfg):
    path = matrix_path(cfg)
    mtime = path.stat().st_mtime
    if _MATRIX_CACHE["mtime"] != mtime:
        _MATRIX_CACHE.update(mtime=mtime, rows=pool.load_matrix(path))
    return _MATRIX_CACHE["rows"]


def real_limits(ttl=120, providers=None):
    """Real account limit windows for each pool subscription Hermes can report on. Hermes
    versions/credentials that cannot (e.g. a long-lived Claude inference token answers the OAuth
    usage endpoint with 403) simply contribute nothing; those subscriptions are balanced from
    the local ledger plus live 429 signals."""
    now = time.time()
    providers = tuple(providers or ("openai-codex",))
    if _LIMIT_CACHE.get("key") == providers and now - _LIMIT_CACHE["ts"] < ttl:
        return _LIMIT_CACHE["data"]
    data = {}
    # Claude subscription windows come from claude_usage (OAuth usage API);
    # OpenCode Console Go models report through opencode.go's own usage endpoint
    # (https://opencode.ai/inference/go/v1/usage); everything else still uses
    # Hermes's fetch_account_usage. All of them fail open: a provider with no
    # readable windows balances on ledger share + live 429 signals.
    from . import claude_usage
    from . import go_subscription
    try:
        from agent.account_usage import fetch_account_usage
    except ImportError:
        fetch_account_usage = None
    for provider in providers:
        try:
            if provider == "anthropic":
                # The Claude Code worker reports the plan's real windows on every run.
                observed = claude_worker.last_limits()
                if observed:
                    data[provider] = observed
                    continue
                usage = claude_usage.fetch_oauth_usage()
                if usage is not None:
                    wins = [w for w in usage.get("windows", [])
                            if w.get("scope", "account") == "account"]
                    extra = usage.get("extra_usage") or {}
                    if extra.get("used_percent") is not None:
                        wins = wins + [{"label": "Extra usage",
                                        "used_percent": extra["used_percent"],
                                        "reset_at": None}]
                    if wins:
                        data[provider] = wins
                continue
            if provider in ("opencode-console", "opencode-go"):
                usage = go_subscription.fetch_usage_windows()
                wins = usage.get("windows", []) if isinstance(usage, dict) else []
                if wins:
                    data[provider] = wins
                continue
            if provider == "claude-code":
                wins = claude_worker.last_limits()
                if wins:
                    data[provider] = wins
                continue
            if provider == "openai-codex" and fetch_account_usage is None:
                from . import codex_subscription
                wins = codex_subscription.fetch_rate_limits()
                if wins:
                    data[provider] = wins
                continue
            if fetch_account_usage is None:
                continue
            snap = fetch_account_usage(provider, read_only=True)
            if snap is not None and snap.available:
                # Model-scoped windows (e.g. Claude "Opus week") cap one family, not the account.
                data[provider] = [
                    {"label": w.label, "used_percent": w.used_percent,
                     "reset_at": w.reset_at.timestamp() if w.reset_at else None}
                    for w in snap.windows if getattr(w, "scope", "account") == "account"]
        except Exception as exc:  # limits are an optimisation; never block routing
            LOG.debug("%s usage unavailable: %s", provider, type(exc).__name__)
    _LIMIT_CACHE.update(ts=now, data=data, key=providers)
    return data


def pool_select(prompt, decision, cfg, key, usage_sink=None, tools_required=False):
    """Rank the whole pool, let Jev choose from a diverse shortlist, return
    (chosen Candidate, reason, ordered failover list of dicts, summary str) or None."""
    rows = matrix_rows(cfg)
    now = time.time()
    s = pool.settings(cfg)
    try:
        usage = [(ts, pool_provider(p), m, i, o) for ts, p, m, i, o in ledger.usage_rows(now - 86400)]
    except (OSError, sqlite3.Error):
        usage = []
    shares = pool.usage_shares(usage, rows, now, prior=s["share_prior_tokens"], providers=s["target_share"])
    health = auth_health.load()
    claude_ok = claude_pool_ok(cfg, decision, tools_required)

    def available(p):
        if p == CLAUDE_POOL_PROVIDER and anthropic_direct(cfg):
            return auth_health.is_available(pool_credential(cfg, p), health)
        if p == CLAUDE_POOL_PROVIDER:
            # Served by the Claude Code worker: its own failures bench the Claude plan.
            return claude_ok and auth_health.is_available(pool_credential(cfg, claude_worker.PROVIDER), health) \
                and auth_health.is_available(pool_credential(cfg, p), health)
        return auth_health.is_available(pool_credential(cfg, p), health)
    ranked = pool.rank(decision.get("workload", "general"), decision.get("difficulty", "moderate"), rows, cfg,
                       shares=shares, limits=real_limits(providers=tuple(s["target_share"])),
                       available=available, now=now)
    if not ranked:
        return None
    short = pool.shortlist(ranked, cfg)
    ident = lambda c: f"{c.provider}::{c.model}"
    choices = {ident(c): pool.describe(c, decision.get("workload", "general"), shares) for c in short}
    picked, reason = router.select_candidate(prompt, choices, cfg, key, ident(short[0]),
                                             usage_sink=usage_sink, instructions=POOL_INSTRUCTIONS)
    if reason.startswith("model_decision_error") or reason == "no_model_decision":
        # OpenRouter Jev unavailable (no key, spend limit, outage): same choice via the chat backends.
        picked, reason = router.select_candidate_via_chat(
            prompt, choices, cfg, decision_chat_fn, ident(short[0]), usage_sink=usage_sink,
            instructions=POOL_INSTRUCTIONS)
    chosen = next((c for c in short if ident(c) == picked), short[0])
    pool.remember(chosen.provider, chosen.model)
    failover = [via_worker(chosen.as_dict(), cfg)] + [via_worker(c.as_dict(), cfg) for c in ranked if c is not chosen][:15]
    day = shares.get(86400, {})
    summary = " ".join(f"{p.split('-')[0]}={day.get(p, 0):.0%}" for p in s["target_share"])
    return chosen, reason, failover, summary


def decision_chat_fn(provider, model, messages):
    result = subscription_completion(provider, model, {"messages": messages})
    return result["choices"][0]["message"]["content"], result.get("usage")


def choose_route(body, headers, states, cfg, key, sid=None, usage_sink=None, turn_id=''):
    messages = body["messages"]
    users = [user_text(m) for m in messages if m.get("role") == "user"]
    latest = users[-1] if users else ""
    if sid is None:
        sid = session_key(body, headers)
    prior = states.get(sid)
    prior_failure_count = int((prior or {}).get("failure_count", 0)) if prior else 0
    failure_signal = bool(latest.strip()) and is_failure_signal(latest)
    # Identical repeat of the same user message: keep the prior decision unless it is
    # a fresh failure report, in which case Jev re-decides the model below.
    if prior and (not users or latest == prior["last_user"]) and not failure_signal:
        return prior["decision"]
    # A tool-only continuation belongs to the last decision. Do not let a tool
    # result become a new user prompt sent to Jev.
    if not latest.strip():
        route, _ = router.pick_subscription(cfg)
        decision = {"route": "subscription", "provider": route["provider"],
                    "model": route["model"], "reason": "no_text", "failure_count": 0}
        states[sid] = {"decision": decision, "last_user": latest, "task": "", "failure_count": 0}
        return decision
    state = {sid: {"route": prior["decision"]["route"], "task": prior["task"]}} if prior else {}
    captured_usage = []
    def sink_with_capture(usage):
        captured_usage.append(usage)
        if usage_sink is not None:
            usage_sink(usage)
    decision = router.resolve(latest, sid, cfg, state, key,
                              credits_checker=router.openrouter_balance, usage_sink=sink_with_capture,
                              decision_chat_fn=decision_chat_fn)
    # A failure-type user message ("yapamıyorsun", "olmadı", "çalışmadı", ...)
    # voids the same-task model pin: Jev re-decides the model even on the same task.
    if failure_signal:
        prior_failure_count += 1
        decision["reason"] = "failure_signal"
        decision["model_reason"] = "failure_redecision"
    if pool_mode(cfg):
        # Every new user prompt is re-decided across the whole pool (no same-task pinning);
        # tool-call continuations of the same prompt returned the prior decision above.
        selected = None
        try:
            selected = pool_select(latest, decision, cfg, key, usage_sink=sink_with_capture,
                                   tools_required=bool(body.get("tools")))
        except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            LOG.warning("pool selection failed (%s); using legacy routing", type(exc).__name__)
        if selected is not None:
            chosen, model_reason, failover, summary = selected
            decision.update(route="subscription", provider=via_worker({"provider": chosen.provider}, cfg)["provider"],
                            model=chosen.model,
                            model_reason=model_reason, alternatives=failover, pool_shares=summary,
                            pool_score=round(chosen.score, 3))
            state[sid]["route"] = "subscription"
        else:
            # Every subscription excluded (exhausted / cooling down): last resort is OpenRouter.
            budget = cfg["routes"]["budget"]
            decision.update(route="budget", provider=budget["provider"], model=budget["model"],
                            reason="all_subscriptions_unavailable")
            decision["model"], decision["model_reason"] = select_upstream(
                latest, decision, cfg, key, bool(body.get("tools")), usage_sink=sink_with_capture)
            state[sid]["route"] = "budget"
    elif prior and decision.get("reason") == "same_task" and decision.get("provider") == prior["decision"].get("provider"):
        if failure_signal:
            # Aynı task ama kullanıcı başarısızlık bildirdi: modeli sabitleme, yeni model seç.
            decision["model"], decision["model_reason"] = select_upstream(
                latest, decision, cfg, key, bool(body.get("tools")), usage_sink=sink_with_capture)
        else:
            decision["model"] = prior["decision"]["model"]
            decision["model_reason"] = "same_task"
    else:
        try:
            decision["model"], decision["model_reason"] = select_upstream(
                latest, decision, cfg, key, bool(body.get("tools")), usage_sink=sink_with_capture)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            if decision["provider"] != "openrouter":
                raise
            LOG.warning("OpenRouter catalog unavailable (%s); using subscription", type(exc).__name__)
            route, _ = router.pick_subscription(cfg)
            decision.update(route="subscription", provider=route["provider"], model=route["model"],
                            model_reason="catalog_unavailable")
            decision["model"], _ = select_upstream(latest, decision, cfg, key,
                                                    bool(body.get("tools")), usage_sink=sink_with_capture)
            state[sid]["route"] = "subscription"
    if cfg.get("fallback_free_only", False) and decision.get("route") == "budget":
        decision = free_fallback(body, decision, cfg, key, usage_sink=sink_with_capture)
    decision["failure_count"] = prior_failure_count if failure_signal else 0
    decision = delegate_to_claude_worker(decision, cfg)
    # One ledger entry per real decision API response, including model selection.
    for usage in captured_usage:
        record_event(sid, "decision", "openrouter", cfg["decision_model"], "routing", "complete",
                     decision.get("reason", ""), decision.get("model_reason", ""), decision["route"], usage,
                     "reported" if isinstance(usage, dict) and usage.get("cost") is not None else "unreported",
                     turn_id=turn_id)
    states[sid] = {"decision": decision, "last_user": latest, "task": state[sid]["task"],
                   "failure_count": decision.get("failure_count", 0)}
    return decision


def free_fallback(body, decision, cfg, key, usage_sink=None):
    """Jev chooses only live, zero-priced candidates; no paid escape hatch."""
    prompt = next((user_text(m) for m in reversed(body.get("messages", []))
                   if m.get("role") == "user"), "")
    # Conservative bound, including tools and the requested output budget.
    context = len(json.dumps(body, ensure_ascii=False)) + int(body.get("max_tokens") or 4096)
    candidates = catalog.free_models(key, bool(body.get("tools")), context)
    if not candidates:
        raise RuntimeError("No verified free model matches this request; paid fallback blocked")
    scores, metric = catalog.benchmark_scores(key, decision.get("workload", "general"))
    # Free ids (`vendor/x:free`, `~vendor/x:free`) must match dated benchmark
    # slugs (`vendor/x-20261015`); unmeasured models stay behind measured ones,
    # newest first among equals. Jev decides from this measured ordering.
    by_key = catalog.index_scores_by_key(scores)
    candidates.sort(key=lambda m: (catalog.catalog_score(by_key, m) if catalog.catalog_score(by_key, m) is not None else -1,
                                   m.get("created") or 0), reverse=True)
    choices = {m["id"]: json.dumps({"name": m.get("name"), "context": m.get("context_length"),
               "benchmark": metric, "score": catalog.catalog_score(by_key, m),
               "description": m.get("description", "")[:600], "price": "verified zero"})
               for m in candidates}
    picked, reason = router.select_candidate(prompt, choices, cfg, key, candidates[0]["id"],
                                             usage_sink=usage_sink)
    if picked not in choices:
        picked = candidates[0]["id"]
    return {**decision, "route": "budget", "provider": "openrouter", "model": picked,
            "free_only": True, "free_remaining": [m["id"] for m in candidates if m["id"] != picked],
            "reason": "free_fallback", "model_reason": reason}


def delegate_to_claude_worker(decision, cfg):
    """Hand a prompt to the Claude Code worker when policy asks for it, keeping
    the original choice (and the rest of the pool) as the failover chain so a
    worker failure or a later Jev re-decision moves to another provider."""
    if not claude_worker.wants(cfg, decision):
        return decision
    chain = list(decision.get("alternatives") or [])
    if not chain:
        subs = cfg["routes"]["subscription"]
        chain = list(subs if isinstance(subs, list) else [subs])
    if decision.get("route") == "subscription" and not any(
            c.get("provider") == decision["provider"] and c.get("model") == decision["model"] for c in chain):
        chain.insert(0, {"provider": decision["provider"], "model": decision["model"]})
    wcfg = claude_worker.config(cfg)
    return {**decision, "route": "subscription", "provider": claude_worker.PROVIDER,
            "model": wcfg["model"] or "claude-code",
            "reason": decision.get("reason", ""), "model_reason": "claude_worker_delegate",
            "alternatives": chain}


def codex_completion(body, model):
    return subscription_completion("openai-codex", model, body)

def subscription_completion(provider, model, body):
    if provider in OPENCODE_PROVIDERS:
        from .go_subscription import complete
    elif provider == "anthropic":
        from .claude_subscription import complete
    elif provider == "openai-codex":
        from .codex_subscription import complete
    else:
        raise ValueError(f"Unsupported subscription provider: {provider}")
    # The downstream handler emits SSE from the completed message.
    return complete({**body, "stream": False}, model)

def subscription_payload(result):
    if isinstance(result, dict):
        choice = result["choices"][0]
        if not isinstance(choice.get("message"), dict):
            raise ValueError("Invalid subscription completion")
        return {**result, "model": "auto", "usage": result.get("usage") or {}}
    choice = result.choices[0]
    message = {"role": "assistant", "content": choice.message.content}
    if choice.message.tool_calls:
        message["tool_calls"] = [
            {"id": t.id, "type": "function", "function": {"name": t.function.name, "arguments": t.function.arguments}}
            for t in choice.message.tool_calls
        ]
    usage = result.usage
    return {"id": "chatcmpl-rw-" + uuid.uuid4().hex, "object": "chat.completion",
            "created": int(time.time()), "model": "auto",
            "choices": [{"index": 0, "message": message, "finish_reason": choice.finish_reason}],
            "usage": {"prompt_tokens": getattr(usage, "prompt_tokens", 0) or 0,
                      "completion_tokens": getattr(usage, "completion_tokens", 0) or 0,
                      "total_tokens": getattr(usage, "total_tokens", 0) or 0}}


def stream_chunks(payload):
    base = {"id": payload["id"], "object": "chat.completion.chunk",
            "created": payload["created"], "model": "auto"}
    msg = payload["choices"][0]["message"]
    yield {**base, "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}
    if msg.get("content"):
        yield {**base, "choices": [{"index": 0, "delta": {"content": msg["content"]}, "finish_reason": None}]}
    for i, tc in enumerate(msg.get("tool_calls", [])):
        yield {**base, "choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, **tc}]}, "finish_reason": None}]}
    yield {**base, "choices": [{"index": 0, "delta": {},
                                "finish_reason": payload["choices"][0]["finish_reason"]}]}


class Handler(BaseHTTPRequestHandler):
    cfg = None
    config_path = paths.routes_file()
    states = {}
    key = ""
    local_token = ""

    def send_json(self, status, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_dashboard_file(self, path, mime, cache_control, csp):
        """Common response path for every file under /dashboard, legacy or React."""
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Cache-Control", cache_control)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Type", mime)
        self.send_header("Content-Security-Policy", csp)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve_dashboard_index(self):
        """`index.html` is never cached (it names the current hashed asset
        filenames), and gets the tightened CSP only when the React build is
        actually present; otherwise fall back to the legacy single file."""
        index = paths.dashboard_index()
        if index.is_file():
            return self.send_dashboard_file(index, "text/html; charset=utf-8", "no-store", REACT_DASHBOARD_CSP)
        legacy = paths.dashboard_html()
        if legacy.is_file():
            return self.send_dashboard_file(legacy, "text/html; charset=utf-8", "no-store", LEGACY_DASHBOARD_CSP)
        return self.send_json(404, {"error": {"message": "dashboard not installed"}})

    def serve_dashboard_asset(self, rel_path):
        """Serve a file from the React build directory, e.g. /dashboard/assets/<hash>.js
        or /dashboard/favicon.svg. Rejects traversal, symlink escapes and any
        extension outside the allowlist; 404s (never 403) so a prober learns
        nothing about what exists. Without a React build there is nothing to
        serve here -- the legacy dashboard is one inline file with no sub-paths."""
        if not paths.dashboard_index().is_file():
            return self.send_json(404, {"error": {"message": "not found"}})
        decoded = urllib.parse.unquote(rel_path)
        if not decoded or decoded.startswith("/") or ".." in decoded.split("/"):
            return self.send_json(404, {"error": {"message": "not found"}})
        base = paths.dashboard_dir().resolve()
        candidate = (base / decoded).resolve()
        try:
            candidate.relative_to(base)
        except ValueError:
            return self.send_json(404, {"error": {"message": "not found"}})
        if not candidate.is_file():
            return self.send_json(404, {"error": {"message": "not found"}})
        mime = DASHBOARD_MIME_TYPES.get(candidate.suffix.lower())
        if mime is None:
            return self.send_json(404, {"error": {"message": "not found"}})
        # Vite-hashed bundles under assets/ are immutable by construction (a
        # content change gets a new filename); everything else (index.html's
        # sibling favicon, any future manifest) gets a short, revalidated TTL.
        hashed = "assets" in candidate.relative_to(base).parts
        cache_control = "public, max-age=31536000, immutable" if hashed else "public, max-age=3600"
        self.send_dashboard_file(candidate, mime, cache_control, REACT_DASHBOARD_CSP)

    def do_GET(self):
        if not management.local_request(self):
            return self.send_json(403, {"error": {"message": "loopback host required"}})
        if self.path.startswith("/api/") and management.get(self):
            return
        if self.path == "/dashboard":
            return self.serve_dashboard_index()
        if self.path.startswith("/dashboard/"):
            return self.serve_dashboard_asset(self.path[len("/dashboard/"):])
        if urllib.parse.urlsplit(self.path).path == "/api/usage":
            # Bearer/session-authenticated (management.get) windowed summary for /routewise.
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                hours = int((query.get("hours") or ["24"])[0])
            except ValueError:
                return self.send_json(400, {"error": {"message": "hours must be an integer"}})
            by = (query.get("by") or ["provider"])[0]
            return self.send_json(200, ledger.usage_report(hours, "model" if by == "model" else "provider"))
        if urllib.parse.urlsplit(self.path).path == "/api/activity":
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            one = lambda k: (query.get(k) or [None])[0]  # noqa: E731
            filters = {k: one(k) for k in ("machine", "harness", "provider", "model", "kind", "status") if one(k) is not None}
            try:
                limit, before, days = int(one("limit") or 200), one("before_id"), int(one("days") or 30)
                before = int(before) if before else None
            except ValueError:
                return self.send_json(400, {"error": {"message": "limit, before_id and days must be integers"}})
            return self.send_json(200, redact_details(self, ledger.activity(filters, limit=limit, before_id=before, days=days), "events"))
        if self.path == "/api/stats":
            import socket
            stats = ledger.snapshot()
            try:
                machine = json.loads(paths.dashboard_host().read_text())['machine']
            except (OSError, ValueError, KeyError, TypeError):
                machine = '—'
            stats['identity'] = {'machine': machine, 'hostname': socket.gethostname(),
                                 'routing_mode': self.get_config().get('routing_mode', 'legacy')}
            return self.send_json(200, redact_details(self, stats, "recent"))
        if self.path == "/api/config":
            return self.send_json(200, self.get_config())
        if self.path == "/api/matrix":
            # Signed-in read (management.get): the capability matrix as built, plus which
            # providers the pool routes to, so the dashboard can say what each row is used for.
            cfg = self.get_config() or {}
            try:
                data = json.loads(matrix_path(cfg).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            return self.send_json(200, {
                "generated_at": data.get("generated_at"),
                "workloads": data.get("workloads") or [],
                "benchmarks": data.get("benchmarks") or {},
                "models": data.get("models") or [],
                "pool_providers": sorted(pool.settings(cfg)["target_share"]),
                "routing_mode": cfg.get("routing_mode", "legacy"),
                "fallback_free_only": bool(cfg.get("fallback_free_only")),
                **matrix_refresh.matrix_status(self.cfg),
            })
        if self.path.startswith("/api/limits"):
            cfg = self.get_config() or {}
            providers = tuple((cfg.get("pool") or {}).get("target_share", {}).keys() or ("openai-codex",))
            # Claude Code runs on the Claude plan: one subscription, one set of windows.
            # Report it once, under the pool name (anthropic -> "Claude"), never twice.
            if claude_worker.enabled(cfg) and not {CLAUDE_POOL_PROVIDER, claude_worker.PROVIDER} & set(providers):
                providers += (claude_worker.PROVIDER,)
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            ttl = 0 if query.get("refresh") else 120
            data = dict(real_limits(providers=providers, ttl=ttl))
            if CLAUDE_POOL_PROVIDER in data:
                data.pop(claude_worker.PROVIDER, None)
            credits = catalog.openrouter_limits(self.key)
            if credits:
                data["openrouter"] = credits
            return self.send_json(200, data)
        if self.path == "/api/integrations/status":
            return self.send_json(200, self.integrations_status())
        if self.path in ("/health", "/v1/models"):
            if self.path == "/health":
                self.send_json(200, {"status": "ok", **matrix_refresh.matrix_status(self.cfg)})
            else:
                self.send_json(200, {"object": "list", "data": [{"id": "auto", "object": "model", "owned_by": "routewise"}]})
            return
        self.send_json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        try:
            return self.handle_post()
        except ValueError as exc:
            message = str(exc) if self.path.startswith("/api/") else "Invalid request or backend response"
            return self.send_json(400, {"error": {"message": message}})
        except Exception as exc:
            LOG.warning("request failed: %s", type(exc).__name__)
            if self.sse_open:
                return self.sse_error("Backend unavailable; see provider status")
            return self.send_json(502, {"error": {"message": "Backend unavailable; see provider status"}})

    def handle_post(self):
        if not management.local_request(self):
            return self.send_json(403, {"error": {"message": "same-origin loopback required"}})
        if self.path not in management.UNAUTHENTICATED_POSTS and not management.authorized(self):
            return self.send_json(401, {"error": {"message": "invalid local bearer token"}})
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.send_json(400, {"error": {"message": "invalid content length"}})
        if size < 1 or size > MAX_REQUEST:
            return self.send_json(413, {"error": {"message": "invalid request size"}})
        try:
            body = json.loads(self.rfile.read(size))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self.send_json(400, {"error": {"message": "malformed JSON"}})

        if not isinstance(body, dict):
            return self.send_json(400, {"error": {"message": "JSON object required"}})
        if self.path.startswith("/api/") and management.post(self, body):
            return

        if self.path == "/v1/chat/completions":
            try:
                clients.set_current(clients.identify(self.headers, self.client_address[0]))
            except Exception:
                clients.set_current(None)
            if body.get("model") != "auto" or not isinstance(body.get("messages"), list) or not body["messages"]:
                return self.send_json(400, {"error": {"message": "model must be auto and messages nonempty"}})
            sid = hashlib.sha256(session_key(body, self.headers).encode()).hexdigest()[:12]
            # Opaque per-turn correlation id for the evolution/linkage feature (docs/evolution/
            # feasibility.md): a Hermes caller that opts in sends its own stable turn id (e.g.
            # derived from the platform_message_id it will persist for the delivered answer) via
            # X-Routewise-Turn; other callers get a locally-generated id so each HTTP call still gets a
            # distinct, joinable turn_id in the ledger, even without caller support.
            turn_id = (self.headers.get("X-Routewise-Turn", "") or self.headers.get("X-Jev-Turn", "") or "")[:200] or uuid.uuid4().hex
            if any(not isinstance(m, dict) or m.get("role") not in ("system", "developer", "user", "assistant", "tool", "function") for m in body["messages"]):
                return self.send_json(400, {"error": {"message": "invalid message structure"}})
            self.eval_ctx = live_observe(sid, body["messages"], self.cfg)
            with management.LOCK:
                # Lazy matrix refresh: a stale (>24h) matrix is rebuilt in the
                # background before this prompt is routed; routing itself never
                # waits on the build and never fails because of it.
                matrix_refresh.maybe_refresh(self.cfg)
                decision = choose_route(body, self.headers, self.states, self.cfg, self.key, sid=sid, usage_sink=None, turn_id=turn_id)
            LOG.info("session=%s workload=%s difficulty=%s route=%s provider=%s model=%s reason=%s model_reason=%s score=%s shares24h=[%s]", sid, decision.get("workload", "general"), decision.get("difficulty", "-"), decision["route"], decision["provider"], decision["model"], decision["reason"], decision.get("model_reason", ""), decision.get("pool_score", "-"), decision.get("pool_shares", ""))
            if decision["provider"] == "openrouter":
                return self.openrouter(body, decision, sid, turn_id)
            payload = self.run_subscription(body, decision, sid, turn_id)
            if payload is None:  # degraded to openrouter mid-request; it already replied
                return
            if not body.get("stream"):
                return self.send_json(200, payload)
            self.open_sse()
            for chunk in stream_chunks(payload):
                self.wfile.write(b"data: " + json.dumps(chunk, ensure_ascii=False).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return

        self.send_json(404, {"error": {"message": "not found"}})

    def run_subscription(self, body, decision, sid, turn_id=''):
        """Execute a subscription-route completion; on a quota/auth failure
        (401/402/403/429) at the moment of the real call -- which `hermes
        auth list` may not know about yet -- mark that exact credential
        cooling down and retry the next healthy subscription candidate, then
        finally degrade to the budget (OpenRouter) route. Returns the OpenAI
        response payload, or None if it already answered via self.openrouter."""
        candidates = decision.get("alternatives") or self.cfg["routes"]["subscription"]
        candidates = candidates if isinstance(candidates, list) else [candidates]
        tried = set()
        while True:
            if decision["provider"] == CLAUDE_POOL_PROVIDER and not anthropic_direct(self.cfg) \
                    and claude_worker_ready(self.cfg):
                # Claude is only reachable through the Claude Code binary (see claude_subscription).
                decision = {**decision, "provider": claude_worker.PROVIDER}
            provider, model = decision["provider"], decision["model"]
            started = time.monotonic()
            try:
                if provider == CLAUDE_POOL_PROVIDER and not anthropic_direct(self.cfg):
                    raise ClaudeRouteDisabled("Anthropic direct is off and the Claude Code worker is unavailable; "
                                              "enable one of them on the dashboard Claude Code page")
                if provider == claude_worker.PROVIDER:
                    with self.heartbeat(body):
                        completion = claude_worker.complete(body, model, sid, self.cfg)
                elif provider == "openai-codex":
                    completion = codex_completion(body, model)
                else:
                    completion = subscription_completion(provider, model, body)
                payload = subscription_payload(completion)
            except Exception as exc:
                code = _status_code(exc)
                tried.add(provider)
                if pool_provider(provider) == CLAUDE_POOL_PROVIDER:
                    tried.update((CLAUDE_POOL_PROVIDER, claude_worker.PROVIDER))
                remaining = [c for c in candidates if c["provider"] not in tried]
                if remaining:
                    target = "%s/%s" % (remaining[0]["provider"], remaining[0]["model"])
                else:
                    budget = self.cfg["routes"]["budget"]
                    target = "budget route (%s)" % ("free OpenRouter model" if self.cfg.get("fallback_free_only", False)
                                                    else "%s/%s" % (budget["provider"], budget["model"]))
                record_event(sid, "inference", provider, model, decision.get("workload", "general"), "error",
                             decision.get("reason", ""), decision.get("model_reason", ""), decision["route"],
                             None, "subscription", turn_id=turn_id,
                             error_class=error_class(exc), latency_ms=_elapsed_ms(started),
                             error_detail=error_detail(exc, failover_to=target))
                if code in QUOTA_STATUS_CODES:
                    # A specific, recognizable quota/auth signal: remember it so the *next*
                    # request skips this credential too, until the provider's own reset hint.
                    auth_health.record_failure(pool_credential(self.cfg, provider),
                                               backoff=pool.backoff_from_error(exc))
                # Whatever the failure (recognized quota code or an opaque
                # internal error, e.g. Hermes's own credential pool reporting
                # "no available entries"), this credential cannot serve this
                # request right now: move on rather than fail the user's turn.
                if remaining:
                    LOG.warning("Subscription %s failed (%s: %s); trying next candidate",
                                provider, type(exc).__name__, code if code is not None else str(exc)[:200])
                    next_candidate = remaining[0]
                    decision = {**decision, "provider": next_candidate["provider"], "model": next_candidate["model"],
                                "reason": "quota_exhausted_failover",
                                "model_reason": "failover_from_" + provider}
                    continue
                LOG.warning("All subscription credentials exhausted/failed (%s: %s); degrading to budget route",
                            type(exc).__name__, code if code is not None else str(exc)[:200])
                if self.cfg.get("fallback_free_only", False):
                    decision = free_fallback(body, decision, self.cfg, self.key)
                else:
                    budget = self.cfg["routes"]["budget"]
                    decision = {**decision, "route": "budget", "provider": budget["provider"],
                                "model": budget["model"], "reason": "all_subscriptions_exhausted"}
                self.openrouter(body, decision, sid, turn_id)
                return None
            latency = _elapsed_ms(started)
            record_event(sid, "inference", provider, model, decision.get("workload", "general"), "complete",
                         decision.get("reason", ""), decision.get("model_reason", ""), decision["route"],
                         payload["usage"], "subscription", turn_id=turn_id, latency_ms=latency)
            live_delivered(sid, self.eval_ctx, provider, model, decision.get("workload", "general"), latency)
            return payload

    def openrouter(self, body, decision, sid, turn_id=''):
        model = decision["model"]
        started = False
        t0 = time.monotonic()
        usage = None
        try:
            key = self.key
            if not key:
                raise RuntimeError("OPENROUTER_API_KEY missing")
            outbound = {**body, "model": model}
            if self.cfg.get("fallback_free_only", False) and decision.get("route") == "budget":
                if not decision.get("free_only"):
                    decision = free_fallback(body, decision, self.cfg, key)
                    return self.openrouter(body, decision, sid, turn_id)
                allowed = {m["id"] for m in catalog.free_models(key, bool(body.get("tools")))}
                if model not in allowed:
                    raise RuntimeError("Free model price/availability changed; paid fallback blocked")
                # Prevent caller-supplied alternate paid models and charged plugins.
                for field in ("models", "route", "plugins", "transforms", "provider"):
                    outbound.pop(field, None)
                outbound["provider"] = {"max_price": {"prompt": 0, "completion": 0, "request": 0}}
            if body.get("stream"):
                outbound["stream_options"] = {**body.get("stream_options", {}), "include_usage": True}
            request = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions",
                json.dumps(outbound).encode(),
                {"Content-Type": "application/json", "Authorization": "Bearer " + key}, method="POST")
            with urllib.request.urlopen(request, timeout=180) as upstream:
                if body.get("stream"):
                    self.open_sse(upstream.status)
                    started = True
                    for line in upstream:
                        if line.startswith(b"data: ") and line.strip() != b"data: [DONE]":
                            event = json.loads(line[6:])
                            if event.get("error"):
                                raise RuntimeError("upstream stream error")
                            if isinstance(event.get("usage"), dict):
                                usage = event["usage"]
                            event["model"] = "auto"
                            line = b"data: " + json.dumps(event, ensure_ascii=False).encode() + b"\n"
                        self.wfile.write(line)
                        self.wfile.flush()
                else:
                    payload = json.load(upstream)
                    usage = payload.get("usage")
                    payload["model"] = "auto"
                latency = _elapsed_ms(t0)
                record_event(sid, "inference", decision["provider"], model,
                    decision.get("workload", "general"), "complete",
                    decision.get("reason", ""), decision.get("model_reason", ""), decision["route"],
                    usage, "reported" if isinstance(usage, dict) and usage.get("cost") is not None else "unreported",
                    turn_id=turn_id, latency_ms=latency)
                live_delivered(sid, self.eval_ctx, decision["provider"], model,
                               decision.get("workload", "general"), latency)
                if not body.get("stream"):
                    return self.send_json(200, payload)
        except Exception as exc:
            record_event(sid, "inference", decision["provider"], model,
                decision.get("workload", "general"), "error",
                decision.get("reason", ""), decision.get("model_reason", ""), decision["route"],
                usage, "reported" if isinstance(usage, dict) and usage.get("cost") is not None else "unreported",
                turn_id=turn_id, error_class="stream_interrupted" if started else error_class(exc),
                latency_ms=_elapsed_ms(t0), error_detail=error_detail(exc))
            code = exc.code if isinstance(exc, urllib.error.HTTPError) else 502
            LOG.warning("OpenRouter failed (%s)", type(exc).__name__)
            if not started:
                remaining = decision.get("free_remaining") or []
                if decision.get("free_only") and remaining:
                    next_decision = {**decision, "model": remaining[0], "free_remaining": remaining[1:]}
                    return self.openrouter(body, next_decision, sid, turn_id)
                if self.sse_open:
                    return self.sse_error("OpenRouter request failed")
                return self.send_json(code, {"error": {"message": "OpenRouter request failed", "code": code}})
            try:
                self.wfile.write(b'data: {"error":{"message":"OpenRouter stream interrupted"}}\n\ndata: [DONE]\n\n')
                self.wfile.flush()
            except OSError:
                pass

    sse_open = False
    eval_ctx = None
    HEARTBEAT_SECONDS = 15

    def open_sse(self, status=200):
        """Send SSE headers once; later writers reuse the open stream."""
        if self.sse_open:
            return
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.sse_open = True

    def sse_error(self, message):
        try:
            self.wfile.write(b"data: " + json.dumps({"error": {"message": message}}).encode()
                             + b"\n\ndata: [DONE]\n\n")
            self.wfile.flush()
        except OSError:
            pass

    def heartbeat(self, body):
        """While a long worker turn runs, keep a streaming client alive with
        empty-delta chunks (clients drop silent streams, e.g. Hermes after 180s,
        and would retry -- re-running the whole worker task)."""
        handler = self

        class _Beat:
            def __enter__(self):
                self.stop = threading.Event()
                self.thread = None
                if not body.get("stream"):
                    return self
                handler.open_sse()
                chunk = {"id": "chatcmpl-rw-" + uuid.uuid4().hex, "object": "chat.completion.chunk",
                         "created": int(time.time()), "model": "auto",
                         "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]}
                data = b"data: " + json.dumps(chunk).encode() + b"\n\n"

                def run():
                    while not self.stop.wait(handler.HEARTBEAT_SECONDS):
                        try:
                            handler.wfile.write(data)
                            handler.wfile.flush()
                        except OSError:
                            return
                self.thread = threading.Thread(target=run, daemon=True)
                self.thread.start()
                return self

            def __exit__(self, *exc):
                self.stop.set()
                if self.thread is not None:
                    self.thread.join()
                return False
        return _Beat()

    def log_message(self, fmt, *args):
        LOG.info(fmt, *args)

    def get_config(self):
        """Return current routes.json configuration."""
        return self.cfg

    def integrations_status(self):
        return management.status(self)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="routewise serve", description="Routewise local provider (loopback only)")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args(argv)
    Handler.cfg = management.validate(router.read_config())
    Handler.key = openrouter_key()
    Handler.local_token = paths.token_file().read_text(encoding="utf-8").strip()
    if not Handler.local_token:
        raise RuntimeError("Empty local proxy token")
    from . import dashboard_users
    dashboard_users.ensure_seeded()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    with ThreadingHTTPServer((HOST, args.port), Handler) as server:
        LOG.info("listening on %s:%s; key available=%s", HOST, args.port, bool(Handler.key))
        server.serve_forever()


if __name__ == "__main__":
    main()
