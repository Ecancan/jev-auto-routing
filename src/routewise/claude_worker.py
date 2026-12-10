"""Claude Code as a steerable worker behind Routewise.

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
  The one exception is made by Routewise itself, which may ask the harness for
  a skill this host lacks before running Claude (see ``skill_bridge``).
* Session continuity: the router session id maps to a Claude Code session id
  (``--resume``); only messages added since the last Claude turn are sent. If
  the earlier history no longer matches (the harness compacted or replaced it),
  a new session gets the whole conversation instead.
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

from . import paths, skill_bridge

PROVIDER = "claude-code"
DEFAULTS = {
    "enabled": False,
    "binary": "",                    # empty = PATH, then ~/.local/bin/claude
    "workdir": "",                   # empty = ~/claude-workspace
    "model": "",                     # empty = Claude Code default for the account
    "permission_mode": "acceptEdits",
    "install_skills": True,          # fetch skills this host lacks from the harness
    "skills_dir": "",                # empty = ~/.claude/skills
    "allowed_tools": ["Skill", "Read", "Glob", "Grep", "Edit", "Write", "WebFetch", "WebSearch",
                      "Bash(git:*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(python3:*)"],
    "disallowed_tools": ["Bash(sudo:*)", "Bash(ssh:*)", "Bash(rm -rf:*)"],
    "max_turns": 25,
    "timeout_seconds": 3600,     # streaming clients stay alive via proxy heartbeats
    "workloads": ["coding", "agentic"],   # Jev workloads delegated to the worker
    "min_difficulty": "medium",           # simple|medium|hard
    "max_transcript_chars": 400000,
    "max_result_chars": 60000,
}
DIFFICULTY_RANK = {"simple": 0, "easy": 0, "medium": 1, "moderate": 1, "hard": 2, "complex": 2}
_LOCK = threading.Lock()
_BINARY_ERRORS = {"not logged in": 401, "please run /login": 401, "invalid api key": 401,
                  "oauth": 401, "rate limit": 429, "usage limit": 429, "limit reached": 429,
                  "overloaded": 429}


class ClaudeWorkerError(RuntimeError):
    """Safe-to-log failure; ``status_code`` mirrors HTTP semantics for failover."""

    def __init__(self, message, status_code=None, detail=None):
        super().__init__(message)
        self.status_code = status_code
        # Operator-only diagnostics (dashboard Activity -> Details); str(exc) stays text-free.
        self.detail = detail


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


TOOL_ARGS_CHARS = 2000
OLD_TOOL_RESULT_CHARS = 2000
OMITTED = "\n[... %d characters omitted ...]\n"


def _clip(text, limit):
    """Keep the head and the tail of an oversized text."""
    if len(text) <= limit:
        return text
    keep = max(limit - 50, 0)
    head = keep // 2
    return text[:head] + OMITTED % (len(text) - keep) + text[len(text) - (keep - head):]


def _call_summary(call):
    func = call.get("function") or {}
    args = func.get("arguments")
    if args and not isinstance(args, str):
        args = json.dumps(args, ensure_ascii=False)
    return "%s(%s)" % (func.get("name", "?"), _clip(args or "", TOOL_ARGS_CHARS))


def render(messages, start, limit):
    """Render messages[start:] as a transcript; the final user turn is the TASK.

    A fresh session (``start == 0``) also gets the harness's system prompt. Over
    ``limit``, old tool results are shortened first; after that the oldest
    messages are dropped, but never the system prompt, the first user request or
    the latest message."""
    system, blocks = [], []          # blocks: (role, text)
    for m in messages[start:]:
        role = m.get("role")
        text = _text(m).strip()
        if role in ("system", "developer"):
            if start == 0 and text:
                system.append(text)
            continue
        if m.get("tool_calls"):
            calls = ", ".join(_call_summary(c) for c in m["tool_calls"])
            text = (text + "\n" if text else "") + f"[requested tools: {calls}]"
        if not text:
            continue
        label = {"user": "USER", "assistant": "ASSISTANT", "tool": "TOOL RESULT", "function": "TOOL RESULT"}.get(role, role.upper())
        blocks.append((role, f"{label}: {text}"))
    if not blocks:
        return ""
    head = []
    if system:
        head.append("SUPERVISOR'S SYSTEM PROMPT (background; the tools it mentions are not yours):\n"
                    + "\n\n".join(system))
    texts = [t for _, t in blocks]

    def size(parts):
        return sum(len(p) + 2 for p in parts)

    for i, (role, text) in enumerate(blocks[:-1]):
        if size(head + texts) <= limit:
            break
        if role in ("tool", "function"):
            texts[i] = _clip(text, OLD_TOOL_RESULT_CHARS)
    if size(head + texts) <= limit:
        return "\n\n".join(head + texts)

    head = [_clip(h, limit // 4) for h in head]
    last = _clip(texts[-1], limit // 2)
    first = next((i for i, (role, _) in enumerate(blocks[:-1]) if role == "user"), None)
    opening = [_clip(texts[first], limit // 8)] if first is not None else []
    room = limit - size(head + opening + [last]) - 80
    recent, i = [], len(blocks) - 2
    while i >= 0 and i != first and len(texts[i]) + 2 <= room:
        room -= len(texts[i]) + 2
        recent.insert(0, texts[i])
        i -= 1
    dropped = len(blocks) - 1 - len(recent) - len(opening)
    gap = ["[... %d earlier messages omitted to fit the context limit ...]" % dropped] if dropped else []
    return "\n\n".join(head + opening + gap + recent + [last])


def _fingerprint(messages):
    """Identifies the history a Claude session has already seen. Only the start
    of each message counts, so harnesses may append per-request context."""
    seen = [(m.get("role"), _text(m).strip()[:200]) for m in messages
            if m.get("role") not in ("system", "developer")]
    return hashlib.sha256(json.dumps(seen, ensure_ascii=False).encode()).hexdigest()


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
    if config(cfg)["enabled"]:
        reply, body = skill_bridge.prepare(body, config(cfg))
        if reply:
            return reply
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
            return {**job["result"], "id": "chatcmpl-rw-" + uuid.uuid4().hex}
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
    # ``consumed`` counts the messages sent plus Claude's own reply.
    sent = max(consumed - 1, 0)
    if consumed > len(messages) or (resume and state.get("history")
                                    and state["history"] != _fingerprint(messages[:sent])):
        resume, consumed = None, 0    # harness compacted/reset history: start fresh
    elif resume and consumed and messages[consumed - 1].get("role") != "assistant":
        consumed -= 1                 # the reply never reached the history; skip nothing
    prompt = render(messages, consumed, wcfg["max_transcript_chars"])
    if not prompt.strip():
        raise ClaudeWorkerError("nothing to send to claude worker", 400)
    if resume is None and len([m for m in messages if m.get("role") in ("user", "assistant", "tool")]) > 1:
        prompt = "Conversation so far (earlier turns may have been answered by other models):\n\n" + prompt

    workdir = Path(wcfg["workdir"] or (paths.HOME / "claude-workspace")).expanduser()
    workdir.mkdir(parents=True, exist_ok=True)
    cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", wcfg["permission_mode"],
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
        raise ClaudeWorkerError("claude worker timed out after %ss" % int(float(wcfg["timeout_seconds"])), 504) from None
    except OSError as exc:
        raise ClaudeWorkerError("claude worker could not start (%s)" % type(exc).__name__, 503) from None

    data, limits = _parse_stream(proc.stdout or "")
    if limits:
        _save_limits(limits)
    if proc.returncode != 0 or data.get("is_error") or not isinstance(data.get("result"), str):
        # Never echo upstream text: only a coarse, classified status. Classify on the
        # final result + stderr only (tool output in the stream must not decide it).
        code = _classify(str(data.get("result", "")) + (proc.stderr or ""))
        if code is None and limits and limits.get("status") == "rejected":
            code = 429
        raise ClaudeWorkerError("claude worker failed (status %s)" % (code or 502), code or 502,
                                detail=failure_summary(proc.returncode, data, proc.stderr, code or 502, limits))

    session = data.get("session_id") or resume
    result = data["result"][: int(wcfg["max_result_chars"])]
    with _LOCK:
        db = _load()
        db[sid] = {"claude_session": session, "consumed": len(messages) + 1,
                   "history": _fingerprint(messages), "ts": int(time.time())}
        for key in [k for k, v in db.items() if time.time() - v.get("ts", 0) > 7 * 86400]:
            db.pop(key, None)
        _save(db)
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("input_tokens", 0) or 0) + int(usage.get("cache_read_input_tokens", 0) or 0) \
        + int(usage.get("cache_creation_input_tokens", 0) or 0)
    completion_tokens = int(usage.get("output_tokens", 0) or 0)
    return {"id": "chatcmpl-rw-" + uuid.uuid4().hex, "object": "chat.completion",
            "created": int(time.time()), "model": "auto",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": result},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                      "total_tokens": prompt_tokens + completion_tokens}}


def failure_summary(returncode, data, stderr, code, limits=None):
    """Diagnostic one-liner for a failed run (shown in the dashboard Activity view).

    Built from Claude Code's own result metadata (subtype, terminal reason, the
    error text it reports when ``is_error``) and the tail of stderr. Tool output
    and the assistant's normal answer text are never included."""
    parts = ["claude worker failed (status %s, exit %s)" % (code, returncode)]
    for key in ("subtype", "terminal_reason", "stop_reason"):
        if data.get(key):
            parts.append("%s=%s" % (key, data[key]))
    if data.get("num_turns") is not None:
        parts.append("turns=%s" % data["num_turns"])
    if limits and limits.get("status") and limits.get("status") != "allowed":
        parts.append("rate_limit=%s" % limits["status"])
    if data.get("is_error") and isinstance(data.get("result"), str) and data["result"].strip():
        parts.append("error: " + " ".join(data["result"].split())[:400])
    elif not data:
        parts.append("no result event in Claude Code output")
    tail = " ".join((stderr or "").split())[-400:]
    if tail:
        parts.append("stderr: " + tail)
    return "; ".join(parts)


# ------------------------------------------------------------ quota windows
WINDOW_LABELS = {"five_hour": "Claude 5h", "seven_day": "Claude weekly",
                 "seven_day_opus": "Claude weekly (Opus)", "seven_day_sonnet": "Claude weekly (Sonnet)"}


def _parse_stream(text):
    """Return (final result dict, latest rate-limit info) from ``stream-json`` output.

    Claude Code reports the subscription's own windows in ``rate_limit_event``;
    nothing here reads credentials. A single legacy ``json`` line also parses."""
    result, limits = {}, None
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "rate_limit_event" and isinstance(event.get("rate_limit_info"), dict):
            limits = event["rate_limit_info"]
        elif event.get("type") == "result" or ("result" in event and "type" not in event):
            result = event
    return result, limits


def _limits_file():
    return paths.var_dir() / "claude_limits.json"


def _save_limits(info):
    windows = []
    for key, win in (info.get("unifiedWindows") or {}).items():
        if not isinstance(win, dict):
            continue
        util = win.get("utilization")
        if isinstance(util, (int, float)) and not isinstance(util, bool):
            windows.append({"label": WINDOW_LABELS.get(key, "Claude " + key.replace("_", " ")),
                            "used_percent": round(float(util) * 100, 1),
                            "reset_at": win.get("resetsAt"), "status": win.get("status")})
    if not windows:
        return
    path = _limits_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"observed_at": int(time.time()), "status": info.get("status"),
                                   "windows": windows}))
        tmp.replace(path)
    except OSError:
        pass


def last_limits(max_age=7 * 86400):
    """Windows observed on the most recent worker run (not a live query)."""
    try:
        data = json.loads(_limits_file().read_text())
    except (OSError, ValueError):
        return None
    observed = data.get("observed_at") or 0
    if time.time() - observed > max_age:
        return None
    return [{**w, "observed_at": observed} for w in data.get("windows", [])]
