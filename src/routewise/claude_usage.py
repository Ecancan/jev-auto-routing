"""Claude usage/limit windows for pool routing (read-only, fail-open).

Two different Anthropic surfaces exist and must not be conflated:

* Subscription (Hermes ``anthropic`` OAuth, Claude Code identity):
  ``GET https://api.anthropic.com/api/oauth/usage`` with the OAuth/setup
  token, ``anthropic-beta: oauth-2025-04-20``. This returns the plan
  windows Jev balances against (``five_hour``, ``seven_day``,
  ``seven_day_opus``, ``seven_day_sonnet`` + ``extra_usage``). It is the
  ONLY source that describes the subscription actually routed through.
  Hermes versions/credentials that cannot answer it (401/403, or a
  long-lived inference token) contribute nothing; routing then falls
  back to ledger share + live 429 signals, exactly as ``proxy.real_limits``
  already does for other providers.

* Admin API (organization, metered ``sk-ant-admin*`` / ``org:admin``):
  ``GET /v1/organizations/rate_limits`` (configured RPM/ITPM/OTPM limits)
  and ``GET /v1/organizations/analytics/usage| cost`` (historical token /
  USD usage). These describe a Console *organization's* API-key billing,
  NOT the Claude subscription. They are exposed here as a separate,
  explicitly credentialed helper (``fetch_admin_usage`` /
  ``fetch_rate_limits``) for reporting/headroom — never as a substitute
  for subscription windows, and never with a subscription OAuth token.

Docs: https://platform.claude.com/docs/en/manage-claude/rate-limits-api
      https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api
      https://platform.claude.com/docs/en/api/rate-limits (response headers:
      anthropic-ratelimit-*-limit/-remaining/-reset, retry-after)

No credential is read beyond what the caller/Hermes resolution already
provides, nothing is logged, and every fetch fails open (``None``) so a
usage outage can never break routing.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone

API_BASE = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2026-10-21"
ANALYTICS_BETA = "analytics-usage-cost-2026-08-24"
OAUTH_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
TIMEOUT = 15

# OAuth usage payload key -> (pool window label, model-scoped?)
_OAUTH_WINDOWS = (
    ("five_hour", "Current session", False),
    ("seven_day", "Current week", False),
    ("seven_day_opus", "Opus week", True),
    ("seven_day_sonnet", "Sonnet week", True),
)


def _parse_dt(value):
    """RFC3339 string -> epoch float | None (Hermes windows use epochs)."""
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _is_oauth_shaped(token):
    """Mirror Hermes's shape test: sk-ant-admin/api/usr/svc are NOT OAuth."""
    if not token or token.startswith(("sk-ant-api", "sk-ant-usr", "sk-ant-svc", "sk-ant-admin")):
        return False
    return token.startswith(("sk-ant-", "eyJ", "cc-"))


def _get_json(url, headers, opener=None):
    req = urllib.request.Request(url, headers=headers)
    open_ = opener or urllib.request.urlopen
    with open_(req, timeout=TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def oauth_windows(payload):
    """OAuth usage payload -> pool limit windows (account-scoped only kept
    by the caller via ``scope``; model-scoped rows are flagged, not dropped,
    so callers/tests can see them — ``proxy.real_limits`` drops them)."""
    windows = []
    for key, label, model_scoped in _OAUTH_WINDOWS:
        src = (payload or {}).get(key) or {}
        used = src.get("utilization")
        if used is None or isinstance(used, bool) or not isinstance(used, (int, float)):
            continue
        pct = float(used) * 100.0 if float(used) <= 1 else float(used)
        windows.append({"label": label, "used_percent": pct,
                        "reset_at": _parse_dt(src.get("resets_at")),
                        "scope": "model" if model_scoped else "account"})
    extra = (payload or {}).get("extra_usage") or {}
    detail = None
    if extra.get("is_enabled"):
        used_c, limit_c = extra.get("used_credits"), extra.get("monthly_limit")
        if isinstance(used_c, (int, float)) and isinstance(limit_c, (int, float)) and limit_c:
            detail = {"type": "extra_usage", "used_credits": float(used_c),
                      "monthly_limit": float(limit_c),
                      "currency": extra.get("currency") or "USD",
                      "used_percent": 100.0 * float(used_c) / float(limit_c)}
    return windows, detail


def _resolve_oauth_token(explicit=None):
    """Explicit token wins; else Hermes's resolver (pool / Claude Code creds
    / env) — in-process only, never copied anywhere. None -> no fetch."""
    token = (explicit or "").strip() if isinstance(explicit, str) else ""
    if token:
        return token
    try:
        from agent.anthropic_credentials import resolve_anthropic_token
        return (resolve_anthropic_token() or "").strip()
    except Exception:
        return (os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
                or os.environ.get("ANTHROPIC_TOKEN") or "").strip()


def fetch_oauth_usage(token=None, opener=None):
    """Subscription windows for the ``anthropic`` pool seat.
    Returns ``{"windows": [...], "extra_usage": {...}|None}`` or None."""
    tok = _resolve_oauth_token(token)
    if not tok or not _is_oauth_shaped(tok):
        return None
    headers = {"Authorization": "Bearer " + tok, "Accept": "application/json",
               "Content-Type": "application/json",
               "anthropic-beta": "oauth-2025-04-20", "User-Agent": "claude-code/2.1.0"}
    try:
        payload = _get_json(OAUTH_USAGE_URL, headers, opener=opener)
    except Exception:
        return None
    windows, extra = oauth_windows(payload if isinstance(payload, dict) else {})
    return {"windows": windows, "extra_usage": extra}


def _admin_headers(key):
    return {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION,
            "Accept": "application/json"}


def fetch_rate_limits(admin_key=None, opener=None):
    """GET /v1/organizations/rate_limits -> configured limiter values.
    Admin key ONLY (``sk-ant-admin*`` or org-admin credential via env
    ``ANTHROPIC_ADMIN_KEY``); a regular Developer/OAuth key is refused
    client-side so it can never be mistaken for subscription headroom."""
    key = (admin_key or os.environ.get("ANTHROPIC_ADMIN_KEY") or "").strip()
    if not key.startswith("sk-ant-admin"):
        return None
    try:
        payload = _get_json(API_BASE + "/v1/organizations/rate_limits",
                            _admin_headers(key), opener=opener)
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def fetch_admin_analytics_usage(admin_key=None, *, starting_at, ending_at,
                                group_by=("model",), time_bucket_width=None,
                                limit=1000, opener=None):
    """GET /v1/organizations/analytics/usage (beta) — historical tokens.

    ``starting_at``/``ending_at`` are RFC3339 strings; ``ending_at`` is
    required when a bucket width is set and ``1m`` spans at most 24h.
    Returns the parsed page dict or None. Admin key only, as above."""
    key = (admin_key or os.environ.get("ANTHROPIC_ADMIN_KEY") or "").strip()
    if not key.startswith("sk-ant-admin"):
        return None
    params = [("starting_at", starting_at), ("ending_at", ending_at), ("limit", str(limit))]
    if time_bucket_width:
        params.append(("time_bucket_width", time_bucket_width))
    for g in group_by or ():
        params.append(("group_by[]", g))
    from urllib.parse import urlencode
    url = API_BASE + "/v1/organizations/analytics/usage?" + urlencode(params)
    headers = _admin_headers(key)
    headers["anthropic-beta"] = ANALYTICS_BETA
    try:
        payload = _get_json(url, headers, opener=opener)
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None
