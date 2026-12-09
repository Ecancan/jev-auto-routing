"""Standalone OpenCode Go usage contract; credentials below are synthetic test fixtures."""
import json

import pytest

from jev_router import go_subscription as go


def test_usage_windows_parses_rolling_weekly_monthly():
    payload = {"usage": {
        "rolling": {"status": "ok", "percent": 12},
        "weekly": {"status": "ok", "percent": 45},
        "monthly": {"status": "ok", "percent": 78},
    }}
    windows = go.usage_windows(payload)
    assert [w["label"] for w in windows] == ["Go rolling (5h)", "Go weekly", "Go monthly"]
    assert [w["used_percent"] for w in windows] == [12.0, 45.0, 78.0]
    assert all(w["scope"] == "account" and w["reset_at"] is None for w in windows)


def test_usage_windows_skips_non_numeric_and_out_of_range():
    payload = {"usage": {
        "rolling": {"status": "ok", "percent": "nineteen"},
        "weekly": {"status": "ok", "percent": 110},
        "monthly": {"status": "ok", "percent": None},
        "annual": {"status": "ok", "percent": 5},
    }}
    assert go.usage_windows(payload) == []


def test_usage_windows_missing_usage_returns_empty():
    assert go.usage_windows({}) == []
    assert go.usage_windows({"usage": {"rolling": {"status": "ok"}}}) == []
    assert go.usage_windows(None) == []


def test_fetch_usage_windows_transport_injected(monkeypatch):
    monkeypatch.setattr(go, "read_go_key", lambda: "go-fixture")
    def transport():
        return {"usage": {"rolling": {"status": "ok", "percent": 5},
                          "weekly": {"status": "ok", "percent": 9}}}
    out = go.fetch_usage_windows(transport=transport)
    assert out is not None
    assert [w["used_percent"] for w in out["windows"]] == [5.0, 9.0]


def test_fetch_usage_windows_no_key_fail_open_none(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "none"))
    assert go.read_go_key() is None
    assert go.fetch_usage_windows() is None


def test_fetch_usage_windows_endpoint_failure_fail_open_none(monkeypatch):
    monkeypatch.setattr(go, "read_go_key", lambda: "go-fixture")
    def boom():
        raise go.GoSubscriptionError("unauthorized", 401)
    assert go.fetch_usage_windows(transport=boom) is None


@pytest.mark.parametrize("bad", [{"usage": None}, {"usage": []}, {"usage": {"rolling": {"status": "ok"}}}])
def test_usage_windows_tolerates_malformed_meters(bad):
    assert go.usage_windows(bad) == []


def test_usage_windows_reports_exhausted_numeric_percent():
    # A numeric 100 (even when status is not "ok") is still a real ceiling the
    # pool must see, so it is reported rather than dropped.
    windows = go.usage_windows({"usage": {"rolling": {"status": "error", "percent": 100}}})
    assert [w["used_percent"] for w in windows] == [100.0]
