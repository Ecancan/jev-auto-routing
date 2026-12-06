"""Lazy matrix refresh: 24h staleness gate, single-flight, stamp persistence.

These tests use an injected build_fn and a temp JEV_ROUTER_VAR_DIR (see
conftest) so no network or real build is involved.
"""
import time

import pytest

from jev_router import matrix_refresh


def _reset():
    matrix_refresh._thread = None
    matrix_refresh._last_attempt = 0.0


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    monkeypatch.setenv("JEV_ROUTER_VAR_DIR", str(tmp_path))
    _reset()
    yield
    _reset()
    if matrix_refresh._thread is not None:
        matrix_refresh._thread.join(timeout=5)


def test_no_stamp_is_stale():
    assert matrix_refresh.last_build_at() == 0.0
    assert matrix_refresh.needs_refresh()


def test_done_today_is_fresh():
    now = time.time()
    matrix_refresh.record_build(now)
    assert not matrix_refresh.needs_refresh(now=now + 3600)
    assert matrix_refresh.needs_refresh(now=now + 25 * 3600)


def test_disabled_by_config():
    assert not matrix_refresh.needs_refresh({"matrix_refresh": {"max_age_seconds": 0}})


def test_maybe_refresh_starts_build_and_records_stamp():
    calls = []

    def build():
        calls.append(1)

    started = matrix_refresh.maybe_refresh(build_fn=build)
    assert started is True
    # wait for the background build + stamp
    for _ in range(100):
        if matrix_refresh.last_build_at() > 0:
            break
        time.sleep(0.05)
    assert calls == [1]
    assert matrix_refresh.last_build_at() > 0
    assert not matrix_refresh.needs_refresh()


def test_maybe_refresh_noop_when_fresh():
    calls = []
    matrix_refresh.record_build()
    assert matrix_refresh.maybe_refresh(build_fn=lambda: calls.append(1)) is False
    assert calls == []


def test_failed_build_keeps_stale_and_cools_down():
    def boom():
        raise RuntimeError("nope")

    assert matrix_refresh.maybe_refresh(build_fn=boom) is True
    # failure: stamp stays empty (stale), but cooldown blocks immediate retry
    for _ in range(100):
        if matrix_refresh._thread is None:
            break
        time.sleep(0.05)
    assert matrix_refresh._thread is None
    assert matrix_refresh.last_build_at() == 0.0
    assert matrix_refresh.maybe_refresh(build_fn=lambda: None) is False
