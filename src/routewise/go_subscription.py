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
import shutil
import subprocess
import time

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
    headers = {"Authorization": "Bearer " + key, "User-Agent": "routewise/0.3.0", "Content-Type": "application/json"}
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


def usage_windows(payload):
    """Parse the Go usage payload into pool limit windows.

    Official contract: ``GET https://opencode.ai/inference/go/v1/usage`` with
    the Go bearer key returns ``{"usage": {"rolling": {...}, "weekly": {...},
    "monthly": {...}}}`` where each meter has ``status`` ("ok" when usable)
    and ``percent`` (0-100 of that window's allowance already spent). The three
    windows are account-scoped (because switching models draws from
    the same allowance) so every one is reported to the pool; a numeric
    percent is included even at 100 so the pool sees the exhaustion, but
    meters without a number are skipped rather than shown as 0.
    """
    usage = (payload or {}).get("usage") if isinstance(payload, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    windows = []
    for name, label in (("rolling", "Go rolling (5h)"), ("weekly", "Go weekly"),
                        ("monthly", "Go monthly")):
        meter = usage.get(name)
        meter = meter if isinstance(meter, dict) else {}
        percent = meter.get("percent")
        if isinstance(percent, bool) or not isinstance(percent, (int, float)):
            continue
        if not 0 <= float(percent) <= 100:
            continue
        windows.append({"label": label, "used_percent": float(percent),
                        "reset_at": None, "scope": "account",
                        "status": meter.get("status")})
    return windows


def fetch_usage_windows(key=None, transport=None):
    """Read-only Go allowance windows for pool balancing; fail-open (None).

    ``transport`` defaults to the authenticated ``_request(USAGE_URL, key)``
    call and is injectable for tests. Returns ``{"windows": [...]}`` (possibly
    empty) or ``None`` when there is no Go credential or the endpoint fails,
    so a usage outage can never break routing.
    """
    key = (key or read_go_key() or "").strip()
    if not key:
        return None
    try:
        payload = transport() if transport is not None else _request(USAGE_URL, key)
    except (GoSubscriptionError, OSError, ValueError):
        return None
    return {"windows": usage_windows(payload)}


def complete(body: dict, model: str) -> dict:
    """Buffered OpenAI completion preserving tools and tool-result messages.

    Check Go entitlement and all allowance windows before inference; never
    intentionally fall back to balance. Account Extra Usage must also be OFF:
    the documented API has no per-request switch to prevent a quota race from
    spending credit if the account has enabled Extra Usage.
    """
    creds = go_credentials()
    if not creds:
        raise GoSubscriptionError("No provider-scoped OpenCode Go credential")
    last = None
    for label, key in creds:
        try:
            return _complete_with(body, model, key)
        except GoSubscriptionError as exc:
            # 401/403: this credential cannot call models (e.g. a usage-only key);
            # try the next one (OpenCode Console sign-in) and skip it for a while.
            if exc.status_code not in (401, 403):
                raise
            _BAD[label] = time.time()
            last = exc
    raise last


def _complete_with(body, model, key):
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
    nested = result["usage"].get("opencode") if isinstance(result.get("usage"), dict) else None
    sources = {(result.get("opencode") or {}).get("billing_source"), (nested or {}).get("billing_source")}
    if sources & {"balance", "byok"} or result.get("cost", 0):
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


_BAD = {}                 # credential label -> time it was refused (401/403)
BAD_TTL = 3600
_CONSOLE = {"token": None, "expires": 0.0}


def _console_cli():
    explicit = os.environ.get("OPENCODE_CONSOLE_CLI", "").strip()
    if explicit:
        return explicit if os.access(explicit, os.X_OK) else None
    found = shutil.which("opencode-console")
    if found:
        return found
    local = paths.HOME / ".local" / "share" / "opencode-console" / "cli" / "opencode-console"
    return str(local) if os.access(local, os.X_OK) else None


def console_token():
    """Access token from an OpenCode Console sign-in (`opencode-console login`).

    On the Go endpoint it bills the workspace's Go plan (response
    usage.opencode.billing_source == "go"); balance/byok billing is still
    rejected by complete(). Set ROUTEWISE_GO_CONSOLE=0 to disable."""
    if paths.env("ROUTEWISE_GO_CONSOLE", "1") == "0":
        return None
    if _CONSOLE["token"] and time.time() < _CONSOLE["expires"]:
        return _CONSOLE["token"]
    cli = _console_cli()
    if not cli:
        return None
    try:
        out = subprocess.run([cli, "token", "--json", "--harness", "routewise/0.3.0"],
                             capture_output=True, text=True, timeout=30)
        text = out.stdout.strip()
        data = json.loads(text.splitlines()[-1]) if out.returncode == 0 and text else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    token = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token.strip():
        return None
    ttl = data.get("expires_in") if isinstance(data.get("expires_in"), (int, float)) else 600
    _CONSOLE.update(token=token.strip(), expires=time.time() + max(60, min(ttl - 300, 3600)))
    return _CONSOLE["token"]


def go_credentials():
    """Ordered (label, secret) list: explicit Go API key, then Console sign-in.
    Credentials refused with 401/403 recently are skipped (unless nothing else is left)."""
    found = []
    key = read_go_key()
    if key:
        found.append(("api_key", key))
    token = console_token()
    if token:
        found.append(("console", token))
    fresh = [c for c in found if time.time() - _BAD.get(c[0], 0) > BAD_TTL]
    return fresh or found
