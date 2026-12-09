"""Lazy, on-request capability-matrix refresh (no cron).

The matrix ages fast: OpenRouter free promotions come and go, benchmark
percentiles shift, and Codex catalogs change. Instead of a scheduler, the
proxy refreshes the matrix inline — but only at the moment a new user prompt
is about to be routed, and only when the last successful build is older than
``max_age_seconds`` (default 24h). The build runs synchronously in a
background thread while the request that triggered it proceeds untouched:
routing never waits on the refresh, and a failed refresh never blocks or
fails a request (the stale matrix keeps serving).

Single-flight: concurrent triggers share one in-flight build. The last
successful build time is persisted in ``var/.matrix_last_build`` so the
24h clock survives restarts; the stamp is only written after a successful
build, so a failure retries on the next prompt (bounded by a cooldown).

Kick-off point: ``maybe_refresh()`` is called from the chat handler before
``choose_route`` — exactly "first message of the day refreshes, then routing
continues". Tool-call continuations never reach it (they reuse the prior
decision inside ``choose_route``), so a refresh can only be triggered by a
genuinely new user prompt.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from . import paths

DEFAULT_MAX_AGE_SECONDS = 24 * 3600
_FAILURE_COOLDOWN_SECONDS = 300

_lock = threading.Lock()
_thread: threading.Thread | None = None
_last_attempt = 0.0


def _stamp_file() -> Path:
    return paths.ensure_var_dir() / ".matrix_last_build"


def last_build_at() -> float:
    """Epoch of the last successful matrix build (0.0 if never recorded)."""
    try:
        return float(_stamp_file().read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return 0.0


def record_build(at: float | None = None) -> None:
    path = _stamp_file()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(f"{at if at is not None else time.time():.0f}\n", encoding="utf-8")
    tmp.replace(path)


def matrix_age_seconds(now: float | None = None) -> float:
    return (now if now is not None else time.time()) - last_build_at()


def needs_refresh(cfg: dict | None = None, now: float | None = None) -> bool:
    age_limit = DEFAULT_MAX_AGE_SECONDS
    if cfg:
        age_limit = int((cfg.get("matrix_refresh") or {}).get("max_age_seconds", DEFAULT_MAX_AGE_SECONDS))
    if age_limit <= 0:
        return False  # refresh disabled by config
    return matrix_age_seconds(now) >= age_limit


def _run_build(build_fn) -> None:
    global _last_attempt, _thread
    try:
        build_fn()
        record_build()
    except SystemExit:
        # build_matrix.build() exits when the OpenRouter key is missing;
        # that is a failed refresh, not a process exit.
        pass
    except Exception:
        pass  # stale matrix keeps serving; next prompt retries after cooldown
    finally:
        with _lock:
            _thread = None


def maybe_refresh(cfg: dict | None = None, build_fn=None, now: float | None = None) -> bool:
    """Start a background matrix rebuild if the matrix is stale.

    Returns True when a build was started (or is already running). Never
    raises and never blocks the caller. ``build_fn`` defaults to the real
    ``scripts/build_matrix.build(probe_live=False)``; it is injectable for
    tests.
    """
    global _last_attempt, _thread
    try:
        if not needs_refresh(cfg, now):
            return False
        with _lock:
            if _thread is not None and _thread.is_alive():
                return True
            if time.time() - _last_attempt < _FAILURE_COOLDOWN_SECONDS and _last_attempt > 0:
                return False
            _last_attempt = time.time() if now is None else now
            _thread = threading.Thread(target=_run_build, args=(build_fn or _default_build,), daemon=True)
            _thread.start()
        return True
    except Exception:
        return False


def _default_build() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "jev_build_matrix", str(paths.repo_root() / "scripts" / "build_matrix.py"))
    if spec is None or spec.loader is None:
        raise RuntimeError("build_matrix.py not found in this install")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build(probe_live=False)


def force_refresh(build_fn=None) -> bool:
    """Operator-requested rebuild from the dashboard: ignores age and cooldown,
    still single-flight. Returns False when a build is already running."""
    global _last_attempt, _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return False
        _last_attempt = time.time()
        _thread = threading.Thread(target=_run_build, args=(build_fn or _default_build,), daemon=True)
        _thread.start()
    return True


def matrix_status(cfg: dict | None = None, now: float | None = None) -> dict:
    """Diagnostics for /health: last build time and staleness."""
    last = last_build_at()
    return {
        "matrix_last_build_at": int(last) if last else None,
        "matrix_age_seconds": int(matrix_age_seconds(now)) if last else None,
        "matrix_refresh_running": bool(_thread is not None and _thread.is_alive()),
        "matrix_stale": needs_refresh(cfg, now),
    }
