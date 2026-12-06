"""OpenCode Go subscription transport, independent of Hermes.

Official contracts: https://opencode.ai/docs/console/go/ and
https://opencode.ai/docs/console/harnesses/#base-urls . Never use the
pay-as-you-go/Zen endpoint or another provider's credential as a fallback.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import hashlib
import urllib.error
import urllib.request

USAGE_URL = "https://opencode.ai/inference/go/v1/usage"
COMPLETIONS_URL = "https://opencode.ai/inference/go/openai/v1/chat/completions"
TIMEOUT = 30


class GoSubscriptionError(RuntimeError):
    """Safe-to-log failure, without credentials or upstream error bodies."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(url, key, body=None):
    # Fixed destinations only; never forward a bearer credential on redirects.
    if url not in (USAGE_URL, COMPLETIONS_URL):
        raise GoSubscriptionError("Unapproved Go endpoint")
    headers = {"Authorization": "Bearer " + key, "User-Agent": "jev-router/0.3.0", "Content-Type": "application/json"}
    if body is not None:
        # Stable over tool continuations: the opening message remains unchanged.
        opening = body.get("messages", [])[:1]
        headers["x-opencode-session"] = hashlib.sha256(json.dumps(opening, sort_keys=True).encode()).hexdigest()
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=TIMEOUT) as response:
            data = json.load(response)
    except urllib.error.HTTPError as exc:
        # Never expose upstream error bodies, which can echo credentials.
        raise GoSubscriptionError("Go request failed (HTTP %s)" % exc.code, exc.code) from None
    except (OSError, ValueError):
        raise GoSubscriptionError("Go transport or JSON response failed") from None
    if not isinstance(data, dict):
        raise GoSubscriptionError("Invalid Go response")
    return data


def complete(body: dict, model: str) -> dict:
    """Buffered OpenAI completion preserving tools and tool-result messages.

    Check Go entitlement and all allowance windows before inference; never
    intentionally fall back to balance. Account Extra Usage must also be OFF:
    the documented API has no per-request switch to prevent a quota race from
    spending credit if the account has enabled Extra Usage.
    """
    key = read_go_key()
    if not key:
        raise GoSubscriptionError("No provider-scoped OpenCode Go credential")
    usage = _request(USAGE_URL, key).get("usage", {})
    for name in ("rolling", "weekly", "monthly"):
        meter = usage.get(name, {}) if isinstance(usage, dict) else {}
        meter = meter if isinstance(meter, dict) else {}
        percent = meter.get("percent")
        if meter.get("status") != "ok" or isinstance(percent, bool) or not isinstance(percent, (int, float)) or not 0 <= percent < 100:
            raise GoSubscriptionError("Go allowance unavailable or exhausted", 429)
    if model.startswith("opencode-go/"):
        model = model[len("opencode-go/"):]
    if not model or "/" in model:
        raise GoSubscriptionError("Expected a Go model ID")
    payload = dict(body, model=model, stream=False)
    payload.pop("stream_options", None)
    result = _request(COMPLETIONS_URL, key, payload)
    if result.get("opencode", {}).get("billing_source") in ("balance", "byok") or result.get("cost", 0):
        raise GoSubscriptionError("Go response reported non-subscription billing; disable Extra Usage")
    if not isinstance(result.get("choices"), list) or not result["choices"]:
        raise GoSubscriptionError("Invalid OpenAI Go completion")
    return result

from . import paths


__all__ = ["read_go_key", "complete", "GoSubscriptionError"]


def read_go_key():
    """Read only explicitly Go-scoped API credentials (never Google/Zen)."""
    key = os.environ.get("OPENCODE_GO_API_KEY", "").strip()
    if key:
        return key
    root = Path(os.environ.get("XDG_DATA_HOME", str(paths.HOME / ".local" / "share")))
    try:
        data = json.loads((root / "opencode" / "auth.json").read_text())
    except (OSError, ValueError):
        return None
    entry = data.get("opencode-go") if isinstance(data, dict) else None
    if isinstance(entry, dict) and entry.get("type") == "api":
        key = entry.get("key")
        if isinstance(key, str) and key.strip():
            return key.strip()
    return None
