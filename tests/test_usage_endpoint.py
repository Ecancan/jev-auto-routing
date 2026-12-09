"""/api/usage: windowed per-provider/model counts, read-only, token required."""
import time

from routewise import ledger, paths


def seed(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "ledger_file", lambda: tmp_path / "u.sqlite3")
    now = time.time()
    rows = [("s", "decision", "openrouter", "typesafe/jev-1.13", "coding", "complete"),
            ("s", "inference", "openai-codex", "gpt-x", "coding", "error"),
            ("s", "inference", "opencode-go", "glm-5.3-flash", "coding", "complete"),
            ("s", "inference", "claude-code", "claude-code", "coding", "complete")]
    for r in rows:
        ledger.record(*r, usage={"prompt_tokens": 10, "completion_tokens": 2})
    return now


def test_missing_ledger_is_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "ledger_file", lambda: tmp_path / "none.sqlite3")
    assert ledger.usage_report(24)["available"] is False


def test_provider_and_model_breakdown(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)
    rep = ledger.usage_report(24)
    assert rep["available"] and rep["decisions"] == 1 and rep["by"] == "provider"
    by = {r["provider"]: r for r in rep["rows"]}
    assert by["openai-codex"]["errors"] == 1 and by["opencode-go"]["ok"] == 1
    assert by["claude-code"]["input_tokens"] == 10 and by["claude-code"]["model"] is None
    assert rep["last_success"]["provider"] in ("opencode-go", "claude-code")
    models = ledger.usage_report(24, "model")["rows"]
    assert {r["model"] for r in models} == {"gpt-x", "glm-5.3-flash", "claude-code"}


def test_hours_are_clamped(monkeypatch, tmp_path):
    seed(monkeypatch, tmp_path)
    assert ledger.usage_report(0)["hours"] == 1
    assert ledger.usage_report(10**6)["hours"] == 24 * 90
