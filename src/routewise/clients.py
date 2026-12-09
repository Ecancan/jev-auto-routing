"""Who sent a request: machine (via Tailscale) and harness (via headers).

Nothing here is a secret and nothing comes from the prompt. The machine name
is resolved from the tailnet address that ``tailscale serve`` puts in
``X-Forwarded-For``; ``tailscale whois`` answers from the local daemon, so a
client cannot choose its own machine name on the tailnet path. The harness
comes from an explicit ``X-Routewise-Client`` header when the client sends
one (the Hermes provider plugin does), otherwise from the User-Agent.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time

WHOIS_TTL = 3600
WHOIS_FAIL_TTL = 300
_CACHE: dict[str, tuple[float, dict]] = {}
_LOCK = threading.Lock()
_CURRENT = threading.local()

TOKEN_RE = re.compile(r"[^A-Za-z0-9._ +()/-]")
# User-Agent product token -> harness name. First match wins.
UA_RULES = (
    (re.compile(r"^opencode/(?:[^/\s]+/)?(?P<v>[0-9][^/\s]*)", re.I), "opencode"),
    (re.compile(r"^hermes(?:-agent)?/(?P<v>[^\s]+)", re.I), "hermes"),
    (re.compile(r"claude-cli/(?P<v>[^\s(]+)", re.I), "claude-code"),
    (re.compile(r"^codex[_-]?(?:cli|exec)?/(?P<v>[^\s]+)", re.I), "codex"),
    (re.compile(r"^OpenAI/Python (?P<v>[^\s]+)", re.I), "python-openai"),
    (re.compile(r"^OpenAI/JS (?P<v>[^\s]+)", re.I), "js-openai"),
    (re.compile(r"^ai-sdk/(?P<v>[^\s]+)", re.I), "ai-sdk"),
    (re.compile(r"^curl/(?P<v>[^\s]+)", re.I), "curl"),
    (re.compile(r"^python-(?:requests|urllib)/?(?P<v>[^\s]*)", re.I), "python"),
)


def _clean(value, limit=64):
    return TOKEN_RE.sub("", str(value or "")).strip()[:limit]


def harness(headers) -> tuple[str, str]:
    """(name, version) of the calling client; ('', '') when nothing identifies it."""
    explicit = headers.get("X-Routewise-Client") or headers.get("X-Jev-Client") or ""
    if explicit:
        name, _, version = explicit.strip().partition("/")
        return _clean(name, 32).lower(), _clean(version, 32)
    agent = (headers.get("User-Agent") or "").strip()
    for pattern, name in UA_RULES:
        match = pattern.search(agent)
        if match:
            return name, _clean(match.group("v"), 32)
    title = headers.get("X-Title") or ""
    if title:
        return _clean(title, 32).lower().replace(" ", "-"), ""
    if agent:
        product = agent.split()[0]
        name, _, version = product.partition("/")
        return _clean(name, 32).lower(), _clean(version, 32)
    return "", ""


def _tailscale():
    return shutil.which("tailscale") or next((p for p in ("/usr/bin/tailscale", "/usr/local/bin/tailscale") if os.path.exists(p)), None)


def whois(address: str, runner=None) -> dict:
    """Machine facts for a tailnet address, cached. Empty dict when unknown."""
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(address)
        if hit and hit[0] > now:
            return hit[1]
    info: dict = {}
    exe = _tailscale() if runner is None else "tailscale"
    if exe:
        try:
            result = (runner or subprocess.run)([exe, "whois", "--json", address], capture_output=True, text=True, timeout=3)
            if result.returncode == 0:
                data = json.loads(result.stdout)
                node = data.get("Node") or {}
                host = node.get("Hostinfo") or {}
                info = {"machine": _clean(node.get("ComputedName") or str(node.get("Name", "")).split(".")[0], 64),
                        "os": _clean(host.get("OS"), 16)}
        except (OSError, ValueError, subprocess.SubprocessError):
            info = {}
    with _LOCK:
        _CACHE[address] = (now + (WHOIS_TTL if info.get("machine") else WHOIS_FAIL_TTL), info)
    return info


def _is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def identify(headers, peer: str, runner=None) -> dict:
    """Client facts for one request: machine, os, harness, version, address."""
    name, version = harness(headers)
    address = peer
    forwarded = (headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    # Only the local tailscale serve (a loopback peer) may tell us the real client address.
    if forwarded and _is_loopback(peer):
        try:
            address = str(ipaddress.ip_address(forwarded))
        except ValueError:
            address = peer
    if _is_loopback(address):
        machine, os_name = socket.gethostname().split(".")[0], ""
    else:
        found = whois(address, runner=runner)
        machine, os_name = found.get("machine", ""), found.get("os", "")
    if not machine:
        machine = _clean(headers.get("X-Routewise-Machine"), 64)
    return {"machine": machine, "os": os_name, "harness": name, "version": version, "address": address}


def set_current(info: dict | None) -> None:
    _CURRENT.info = info


def current() -> dict:
    return getattr(_CURRENT, "info", None) or {}
