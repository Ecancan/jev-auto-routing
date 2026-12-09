"""Codex (account/rateLimits/read) and Claude Code (rate_limit_event) quota windows."""
import json
import time

from routewise import claude_worker as cw
from routewise import codex_subscription as cs
from routewise import paths, proxy

STREAM = "\n".join([
    json.dumps({"type": "system", "subtype": "init"}),
    json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {
        "five_hour": {"utilization": 0.21, "resetsAt": 1796851200, "status": "allowed"},
        "seven_day": {"utilization": 0.08, "resetsAt": 1797249600, "status": "allowed"}}}}),
    json.dumps({"type": "assistant", "message": {"content": "rate limit oauth words in tool output"}}),
    json.dumps({"type": "result", "is_error": False, "result": "done", "session_id": "s1", "usage": {}}),
])


def test_stream_parse_and_saved_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "var_dir", lambda: tmp_path)
    result, info = cw._parse_stream(STREAM)
    assert result["result"] == "done" and info["status"] == "allowed"
    cw._save_limits(info)
    wins = cw.last_limits()
    assert [(w["label"], w["used_percent"]) for w in wins] == [("Claude 5h", 21.0), ("Claude weekly", 8.0)]
    assert wins[0]["reset_at"] == 1796851200 and wins[0]["observed_at"] <= time.time()
    # legacy single-line json still parses
    assert cw._parse_stream(json.dumps({"result": "x", "is_error": False}))[0]["result"] == "x"


def test_stale_or_missing_claude_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "var_dir", lambda: tmp_path)
    assert cw.last_limits() is None
    (tmp_path / "claude_limits.json").write_text(json.dumps({"observed_at": 1, "windows": [{"label": "x", "used_percent": 1}]}))
    assert cw.last_limits() is None


class FakeServer:
    def __init__(self):
        self.calls = []

    def request(self, method, params):
        self.calls.append(method)
        if method == "account/rateLimits/read":
            return {"rateLimits": {"primary": {"usedPercent": 0, "windowDurationMins": 300, "resetsAt": 10},
                                   "secondary": {"usedPercent": 100, "windowDurationMins": 10080, "resetsAt": 20}}}
        return {}

    def close(self):
        pass


def test_codex_rate_limits(monkeypatch):
    monkeypatch.setattr(cs, "_ensure_codex_available", lambda: None)
    monkeypatch.setattr(cs, "_Server", FakeServer)
    assert cs.fetch_rate_limits() == [{"label": "Codex 5h", "used_percent": 0.0, "reset_at": 10},
                                      {"label": "Codex weekly", "used_percent": 100.0, "reset_at": 20}]


def test_codex_rate_limits_fail_open(monkeypatch):
    def boom():
        raise RuntimeError("no codex")
    monkeypatch.setattr(cs, "_ensure_codex_available", boom)
    assert cs.fetch_rate_limits() is None


def test_real_limits_includes_codex_and_claude(monkeypatch):
    proxy._LIMIT_CACHE.update(ts=0.0, data={}, key=None)
    monkeypatch.setattr(cs, "fetch_rate_limits", lambda: [{"label": "Codex weekly", "used_percent": 100.0}])
    monkeypatch.setattr(cw, "last_limits", lambda: [{"label": "Claude 5h", "used_percent": 21.0}])
    data = proxy.real_limits(ttl=0, providers=("openai-codex", "claude-code"))
    assert data["openai-codex"][0]["label"] == "Codex weekly"
    assert data["claude-code"][0]["used_percent"] == 21.0
