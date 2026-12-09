"""Claude Code as a steerable worker behind the Jev router.

This is NOT a Chat Completions transport. When Jev (or the worker policy)
delegates a prompt here, the unmodified ``claude`` binary -- signed in on this
host by the account owner -- runs the task with its *own* tools (read, edit,
bash ...) inside a dedicated workspace and the final report comes back to the
calling harness as a plain assistant message.  The harness (Hermes, OpenCode)
reviews the report, and the next user turn is re-decided by Jev, which may
hand it to another model/provider or resume the same Claude Code session.

Design rules
* No OAuth token is read, copied or forwarded; only the binary is executed.
* The harness's tool schemas are ignored: Claude never returns ``tool_calls``.
* Session continuity: the router session id maps to a Claude Code session id
  (``--resume``); only messages added since the last Claude turn are sent.
* Fails closed with ``ClaudeWorkerError`` (carrying an HTTP-like status) so the
  proxy can fail over to the next subscription candidate.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import paths

PROVIDER = "claude-code"
DEFAULTS = {
    "enabled": False,
    "binary": "",                    # empty = PATH, then ~/.local/bin/claude
    "workdir": "",                   # empty = ~/claude-workspace
    "model": "",                     # empty = Claude Code default for the account
    "permission_mode": "acceptEdits",
    "allowed_tools": ["Read", "Glob", "Grep", "Edit", "Write", "WebFetch", "WebSearch",
                      "Bash(git:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(python3:*)"],
    "disallowed_tools": ["Bash(sudo:*)", "Bash(ssh:*)", "Bash(rm -rf:*)"],
    "max_turns": 25,
    "timeout_seconds": 3600,     # streaming clients stay alive via proxy heartbeats
    "workloads": ["coding", "agentic"],   # Jev workloads delegated to the worker
    "min_difficulty": "medium",           # simple|medium|hard
    "max_transcript_chars": 24000,
    "max_result_chars": 60000,
}
DIFFICULTY_RANK = {"simple": 0, "easy": 0, "medium": 1, "moderate": 1, "hard": 2, "complex": 2}
_LOCK = threading.Lock()
_BINARY_ERRORS = {"not logged in": 401, "please run /login": 401, "invalid api key": 401,
                  "oauth": 401, "rate limit": 429, "usage limit": 429, "limit reached": 429,
                  "overloaded": 429}


class ClaudeWorkerError(RuntimeError):
    """Safe-to-log failure; ``status_code`` mirrors HTTP semantics for failover."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def config(cfg):
    merged = dict(DEFAULTS)
    merged.update((cfg or {}).get("claude_worker") or {})
    return merged


def enabled(cfg):
    return bool(config(cfg).get("enabled"))


def binary_path(wcfg):
    if wcfg.get("binary"):
        return wcfg["binary"] if os.access(wcfg["binary"], os.X_OK) else None
    found = shutil.which("claude")
    if found:
        return found
    local = paths.HOME / ".local" / "bin" / "claude"
    return str(local) if os.access(local, os.X_OK) else None


def wants(cfg, decision):
    """Policy: should this routed prompt be delegated to the worker?"""
    wcfg = config(cfg)
    if not wcfg["enabled"] or decision.get("provider") == PROVIDER:
        return False
    if decision.get("route") == "budget" and decision.get("reason", "").startswith("all_subscriptions"):
        return False  # nothing subscription-backed is wanted; keep the cost path as is
    if decision.get("workload") not in set(wcfg["workloads"]):
        return False
    need = DIFFICULTY_RANK.get(str(wcfg["min_difficulty"]).lower(), 1)
    return DIFFICULTY_RANK.get(str(decision.get("difficulty", "simple")).lower(), 0) >= need \
        and binary_path(wcfg) is not None


# ---------------------------------------------------------------- session map
def _state_file():
    return paths.var_dir() / "claude_worker_sessions.json"


def _load():
    try:
        data = json.loads(_state_file().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data):
    path = _state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


# ------------------------------------------------------------- prompt render
def _text(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def render(messages, start, limit):
    """Render messages[start:] as a transcript; the final user turn is the TASK."""
    lines = []
    for m in messages[start:]:
        role = m.get("role")
        if role in ("system", "developer"):
            continue
        text = _text(m).strip()
        if m.get("tool_calls"):
            calls = ", ".join(c.get("function", {}).get("name", "?") for c in m["tool_calls"])
            text = (text + "\n" if text else "") + f"[requested tools: {calls}]"
        if not text:
            continue
        label = {"user": "USER", "assistant": "ASSISTANT", "tool": "TOOL RESULT", "function": "TOOL RESULT"}.get(role, role.upper())
        lines.append(f"{label}: {text}")
    out = "\n\n".join(lines)
    return out[-limit:] if len(out) > limit else out


SYSTEM_NOTE = (
    "You are a worker agent steered by a supervising agent through a router. Do the task with your own "
    "tools inside the current workspace, then finish with a concise report: what you did, files changed, "
    "results/outputs, and anything unfinished or needing a decision. The supervisor will review your "
    "report and may hand follow-up work to you or to another model. Never ask interactive questions."
)


# --------------------------------------------------------------------- runner
def _classify(text):
    low = text.lower()
    for needle, code in _BINARY_ERRORS.items():
        if needle in low:
            return code
    return None


_JOBS = {}            # request key -> {"done": Event, "result": dict|None, "error": exc|None, "ts": float}
_JOBS_LOCK = threading.Lock()
JOB_TTL = 6 * 3600


def _job_key(body, sid):
    msgs = json.dumps(body.get("messages") or [], sort_keys=True, ensure_ascii=False)
    return sid + ":" + hashlib.sha256(msgs.encode()).hexdigest()


def complete(body, model, sid, cfg):
    """Idempotent worker turn. The worker keeps running when the client
    disconnects; an identical retry (same session + same messages) attaches to
    the running job or receives the finished result instead of re-running
    Claude. Failures are not cached, so a retry after an error runs again."""
    key = _job_key(body, sid)
    now = time.time()
    with _JOBS_LOCK:
        for k in [k for k, j in _JOBS.items() if j["done"].is_set() and now - j["ts"] > JOB_TTL]:
            _JOBS.pop(k, None)
        job = _JOBS.get(key)
        owner = job is None
        if owner:
            job = _JOBS[key] = {"done": threading.Event(), "result": None, "error": None, "ts": now}
    if not owner:
        job["done"].wait(float(config(cfg)["timeout_seconds"]) + 60)
        if job["result"] is not None:
            return {**job["result"], "id": "chatcmpl-jev-" + uuid.uuid4().hex}
        raise job["error"] or ClaudeWorkerError("claude worker job did not finish", 504)
    try:
        job["result"] = _run(body, model, sid, cfg)
        return job["result"]
    except Exception as exc:
        job["error"] = exc
        with _JOBS_LOCK:
            _JOBS.pop(key, None)
        raise
    finally:
        job["ts"] = time.time()
        job["done"].set()


def _run(body, model, sid, cfg):
    """Run one Claude Code turn and return an OpenAI-compatible completion dict."""
    wcfg = config(cfg)
    if not wcfg["enabled"]:
        raise ClaudeWorkerError("claude worker disabled", 403)
    exe = binary_path(wcfg)
    if not exe:
        raise ClaudeWorkerError("claude binary not found", 503)
    messages = body.get("messages") or []
    with _LOCK:
        state = _load().get(sid) or {}
    resume = state.get("claude_session")
    consumed = state.get("consumed", 0) if resume else 0
    if consumed > len(messages):      # harness compacted/reset history: start fresh
        resume, consumed = None, 0
    prompt = render(messages, consumed, wcfg["max_transcript_chars"])
    if not prompt.strip():
        raise ClaudeWorkerError("nothing to send to claude worker", 400)
    if resume is None and len([m for m in messages if m.get("role") in ("user", "assistant", "tool")]) > 1:
        prompt = "Conversation so far (earlier turns may have been answered by other models):\n\n" + prompt

    workdir = Path(wcfg["workdir"] or (paths.HOME / "claude-workspace")).expanduser()
    workdir.mkdir(parents=True, exist_ok=True)
    cmd = [exe, "-p", "--output-format", "json", "--permission-mode", wcfg["permission_mode"],
           "--max-turns", str(int(wcfg["max_turns"])), "--append-system-prompt", SYSTEM_NOTE]
    if wcfg["allowed_tools"]:
        cmd += ["--allowedTools", ",".join(wcfg["allowed_tools"])]
    if wcfg["disallowed_tools"]:
        cmd += ["--disallowedTools", ",".join(wcfg["disallowed_tools"])]
    chosen = wcfg["model"] or (model if model and model != PROVIDER else "")
    if chosen:
        cmd += ["--model", chosen]
    if resume:
        cmd += ["--resume", resume]
    env = {k: v for k, v in os.environ.items()
           if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN")}
    env["PATH"] = str(Path(exe).parent) + os.pathsep + env.get("PATH", "")
    try:
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=workdir, env=env,
                              timeout=float(wcfg["timeout_seconds"]))
    except subprocess.TimeoutExpired:
        raise ClaudeWorkerError("claude worker timed out", 504) from None
    except OSError:
        raise ClaudeWorkerError("claude worker could not start", 503) from None

    raw = (proc.stdout or "").strip()
    try:
        data = json.loads(raw.splitlines()[-1]) if raw else {}
    except ValueError:
        data = {}
    if proc.returncode != 0 or data.get("is_error") or not isinstance(data.get("result"), str):
        # Never echo upstream text: only a coarse, classified status.
        code = _classify(str(data.get("result", "")) + (proc.stderr or "") + raw) or 502
        raise ClaudeWorkerError("claude worker failed (status %s)" % code, code)

    session = data.get("session_id") or resume
    result = data["result"][: int(wcfg["max_result_chars"])]
    with _LOCK:
        db = _load()
        db[sid] = {"claude_session": session, "consumed": len(messages) + 1, "ts": int(time.time())}
        for key in [k for k, v in db.items() if time.time() - v.get("ts", 0) > 7 * 86400]:
            db.pop(key, None)
        _save(db)
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("input_tokens", 0) or 0) + int(usage.get("cache_read_input_tokens", 0) or 0) \
        + int(usage.get("cache_creation_input_tokens", 0) or 0)
    completion_tokens = int(usage.get("output_tokens", 0) or 0)
    return {"id": "chatcmpl-jev-" + uuid.uuid4().hex, "object": "chat.completion",
            "created": int(time.time()), "model": "auto",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": result},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                      "total_tokens": prompt_tokens + completion_tokens}}
