#!/usr/bin/env python3
"""Subscription credential health, parsed from `hermes auth list`.

Lets the router skip a subscription candidate that is currently
rate-limited (429) or failing auth (401) until Hermes itself reports the
credential usable again (explicit reset countdown) or a short backoff
elapses (no countdown given, e.g. a stale/expired key needing re-auth).
Fails open: if the check itself errors, treat credentials as available
rather than wedge all subscription routing shut.
"""
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

CACHE_PATH = Path.home() / ".config" / "jev-router" / "auth_health.json"
CACHE_TTL = 60  # seconds; avoid shelling out on every single turn
AUTH_FAIL_BACKOFF = 900  # 15 min retry backoff when no explicit reset time is given

_PROVIDER_HEADER_RE = re.compile(r"^(\S[\w.\-]*)\s*\(\d+ credentials?\)")
_DURATION_RE = re.compile(r"\((\d+)h\s*(\d+)m\s+left\)")
_RATE_LIMIT_RE = re.compile(r"rate-limited \(429\)")
_AUTH_FAIL_RE = re.compile(r"auth failed|authentication_error|\(401\)")


def _hermes_executable():
    """Resolve the `hermes` CLI even when this process's PATH was started
    minimally (e.g. a background server launched outside a login shell),
    which otherwise makes every health check silently fail closed-open
    (empty result -> every credential looks available)."""
    found = shutil.which("hermes")
    if found:
        return found
    for candidate in (Path.home() / ".local" / "bin" / "hermes", Path.home() / "bin" / "hermes"):
        if candidate.is_file():
            return str(candidate)
    return "hermes"


def _parse_auth_list(text):
    """Return {provider: {"ok": bool, "retry_after": epoch|None, "detail": str}}."""
    providers = {}
    current = None
    now = time.time()
    for raw_line in text.splitlines():
        header = _PROVIDER_HEADER_RE.match(raw_line.strip())
        if header:
            current = header.group(1)
            continue
        line = raw_line.strip()
        if current is None or "id=" not in line:
            continue
        if _RATE_LIMIT_RE.search(line):
            m = _DURATION_RE.search(line)
            retry_after = now + (int(m.group(1)) * 3600 + int(m.group(2)) * 60) if m else now + AUTH_FAIL_BACKOFF
            info = {"ok": False, "retry_after": retry_after, "detail": line}
        elif _AUTH_FAIL_RE.search(line):
            info = {"ok": False, "retry_after": now + AUTH_FAIL_BACKOFF, "detail": line}
        else:
            info = {"ok": True, "retry_after": None, "detail": line}
        prev = providers.get(current)
        # A provider can list several credentials; one healthy credential is enough.
        if prev is None or (not prev["ok"] and info["ok"]):
            providers[current] = info
    return providers


def refresh(run=subprocess.run):
    try:
        result = run([_hermes_executable(), "auth", "list"], capture_output=True, text=True, timeout=15)
        providers = _parse_auth_list(result.stdout or "")
    except (OSError, subprocess.SubprocessError, ValueError):
        providers = {}
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"checked_at": time.time(), "providers": providers}), encoding="utf-8")
        tmp.replace(CACHE_PATH)
    except OSError:
        pass
    return providers


def load(ttl=CACHE_TTL, run=subprocess.run):
    try:
        payload = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        if time.time() - payload.get("checked_at", 0) < ttl:
            return payload["providers"]
    except (FileNotFoundError, json.JSONDecodeError, KeyError, OSError):
        pass
    return refresh(run=run)


def is_available(credential, providers=None, run=subprocess.run):
    """True when `credential` (a provider name as it appears in `hermes auth list`)
    has no known cooldown, or its cooldown has elapsed. Unknown credentials
    (e.g. openrouter, not part of the subscription auth list) are assumed
    available -- this function only ever restricts known, checked names."""
    if providers is None:
        providers = load(run=run)
    info = providers.get(credential)
    if info is None or info["ok"]:
        return True
    return info["retry_after"] is not None and time.time() >= info["retry_after"]


def record_failure(credential, backoff=AUTH_FAIL_BACKOFF, run=subprocess.run):
    """Mark `credential` unavailable for `backoff` seconds from now.

    For failures `hermes auth list` cannot see yet (e.g. a 402 Payment
    Required from the upstream at the moment of an actual inference call,
    which is not the same as the 401/429 states Hermes's own auth list
    tracks). Merges into the existing cached snapshot so other providers'
    statuses are preserved."""
    providers = load(run=run)
    providers[credential] = {"ok": False, "retry_after": time.time() + backoff, "detail": "runtime_quota_error"}
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"checked_at": time.time(), "providers": providers}), encoding="utf-8")
        tmp.replace(CACHE_PATH)
    except OSError:
        pass
    return providers


def retry_eta(credential, providers=None, run=subprocess.run):
    """Seconds until `credential` may become available again, or None if available/unknown."""
    if providers is None:
        providers = load(run=run)
    info = providers.get(credential)
    if info is None or info["ok"]:
        return None
    retry_after = info.get("retry_after")
    return max(0, retry_after - time.time()) if retry_after else None
