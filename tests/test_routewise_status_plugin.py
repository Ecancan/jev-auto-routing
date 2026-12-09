"""Hermes /routewise status plugin (integrations/hermes/routewise-status)."""
import importlib.util
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "rw_report", Path(__file__).resolve().parents[1] / "integrations" / "hermes" / "routewise-status" / "report.py")
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)

USAGE = {"available": True, "hours": 24, "by": "provider", "decisions": 3,
         "last_success": {"ts": 1796800000, "provider": "claude-code", "model": "claude-code"},
         "rows": [{"provider": "claude-code", "model": None, "calls": 2, "ok": 2, "errors": 0,
                   "input_tokens": 91000, "output_tokens": 2600, "cost_usd": 0},
                  {"provider": "openai-codex", "model": None, "calls": 4, "ok": 0, "errors": 4,
                   "input_tokens": 0, "output_tokens": 0, "cost_usd": 0}]}
LIMITS = {"opencode-go": [{"label": "Go monthly", "used_percent": 67.0}], "openai-codex": []}


class Opener:
    def __init__(self, payloads, fail=None):
        self.payloads, self.fail, self.seen = payloads, fail, []

    def __call__(self, req, timeout):
        self.seen.append((req.full_url, req.get_header("Authorization")))
        if self.fail:
            raise self.fail
        path = req.full_url.split(".net", 1)[-1] if ".net" in req.full_url else req.full_url
        key = "/api/limits" if "/api/limits" in path else "/api/usage"
        return io.BytesIO(json.dumps(self.payloads[key]).encode())


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("ROUTEWISE_STATUS_URL", "https://rw.example.ts.net/v1")
    monkeypatch.setenv("ROUTEWISE_REMOTE_API_KEY", "fixture-token")


def test_default_report_counts_and_quota():
    op = Opener({"/api/usage": USAGE, "/api/limits": LIMITS})
    text = report.build("", opener=op)
    assert "Routewise — son 1g" in text and "Routing kararı: 3" in text
    assert "claude-code: 2 çağrı (2 ok, 0 hata) · 91.0k in / 2.6k out" in text
    assert "openai-codex: 4 çağrı (0 ok, 4 hata)" in text
    assert "Go monthly %67" in text and "openai-codex: bilinmiyor" in text
    assert op.seen[0] == ("https://rw.example.ts.net/api/usage?hours=24&by=provider", "Bearer fixture-token")


def test_window_and_models_and_limits_args():
    op = Opener({"/api/usage": {**USAGE, "hours": 168}, "/api/limits": LIMITS})
    assert "son 7g" in report.build("7d", opener=op)
    assert op.seen[0][0].endswith("hours=168&by=provider")
    op = Opener({"/api/usage": {**USAGE, "by": "model"}, "/api/limits": LIMITS})
    assert "· models" in report.build("models", opener=op)
    assert op.seen[0][0].endswith("by=model") and len(op.seen) == 1
    op = Opener({"/api/usage": {**USAGE, "by": "model"}, "/api/limits": LIMITS})
    report.build("modeller", opener=op)                       # legacy spelling still works
    assert op.seen[0][0].endswith("by=model")
    op = Opener({"/api/limits": LIMITS})
    assert "kota pencereleri" in report.build("limits", opener=op)
    assert "kota pencereleri" in report.build("limitler", opener=Opener({"/api/limits": LIMITS}))
    assert "models" in report.build("help") and "modeller" not in report.build("help")


def test_token_from_env_file_and_missing_config(monkeypatch, tmp_path):
    monkeypatch.delenv("ROUTEWISE_REMOTE_API_KEY")
    (tmp_path / ".env").write_text("ROUTEWISE_REMOTE_API_KEY=file-token\n")
    op = Opener({"/api/usage": USAGE, "/api/limits": LIMITS})
    report.build("", opener=op)
    assert op.seen[0][1] == "Bearer file-token"
    monkeypatch.delenv("ROUTEWISE_STATUS_URL")
    assert "ayarı eksik" in report.build("")
    (tmp_path / "routewise-status.json").write_text(json.dumps({"base_url": "https://x.ts.net"}))
    op = Opener({"/api/usage": USAGE, "/api/limits": LIMITS})
    report.build("", opener=op)
    assert op.seen[0][0].startswith("https://x.ts.net/api/usage")


def test_errors_are_reported_not_faked():
    assert "HTTP 401" in report.build("", opener=Opener({}, fail=urllib.error.HTTPError("u", 401, "x", {}, None)))
    assert "ulaşılamadı" in report.build("", opener=Opener({}, fail=OSError("down")))
    assert "ledger bulunamadı" in report.build("", opener=Opener({"/api/usage": {"available": False}, "/api/limits": {}}))
    assert report.build("help").startswith("/routewise")


def test_limits_show_reset_and_observation_age():
    now = int(__import__("time").time())
    limits = {"openai-codex": [{"label": "Codex weekly", "used_percent": 100, "reset_at": now + 3600}],
              "claude-code": [{"label": "Claude 5h", "used_percent": 21, "reset_at": now + 60, "observed_at": now - 600}]}
    text = report.build("limits", opener=Opener({"/api/limits": limits}))
    assert "Codex weekly %100 (sıfırlanma" in text
    assert "Claude 5h %21" in text and "son ölçüm 10dk önce" in text


def test_openrouter_credit_lines():
    limits = {"openrouter": [{"label": "Credits", "used_percent": 77.9, "balance_usd": 7.06, "total_usd": 31.98},
                             {"label": "Free models (daily)", "used_percent": 25.9, "detail": "259/1000"},
                             {"label": "Key spend", "spend_usd": {"day": 0.33, "week": 0.58, "month": 6.13}}]}
    text = report.build("limits", opener=Opener({"/api/limits": limits}))
    assert "Credits %78 — $7.06 kaldı / $31.98" in text
    assert "Free models (daily) %26 (259/1000)" in text
    assert "harcama bugün $0.33, hafta $0.58, ay $6.13" in text
