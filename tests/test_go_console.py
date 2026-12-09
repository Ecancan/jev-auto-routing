"""OpenCode Console sign-in as a Go credential (synthetic fixtures)."""
import json
import stat
import sys

import pytest

from routewise import go_subscription as go

OK_USAGE = {"usage": {n: {"status": "ok", "percent": 0} for n in ("rolling", "weekly", "monthly")}}


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    go._BAD.clear()
    go._CONSOLE.update(token=None, expires=0.0)
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    yield


def fake_cli(tmp_path, payload, code=0):
    exe = tmp_path / "opencode-console"
    exe.write_text("#!%s\nimport sys\nprint(%r)\nsys.exit(%d)\n" % (sys.executable, json.dumps(payload), code))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(exe)


def test_console_token_read_and_cached(tmp_path, monkeypatch):
    monkeypatch.setenv("ROUTEWISE_GO_CONSOLE", "1")
    monkeypatch.setenv("OPENCODE_CONSOLE_CLI", fake_cli(tmp_path, {"access_token": "console-fixture", "expires_in": 9999}))
    assert go.console_token() == "console-fixture"
    monkeypatch.setenv("OPENCODE_CONSOLE_CLI", "/nonexistent")
    assert go.console_token() == "console-fixture"          # cached


def test_console_disabled_or_failing(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCODE_CONSOLE_CLI", fake_cli(tmp_path, {"access_token": "x"}))
    monkeypatch.setenv("ROUTEWISE_GO_CONSOLE", "0")
    assert go.console_token() is None
    monkeypatch.setenv("ROUTEWISE_GO_CONSOLE", "1")
    monkeypatch.setenv("OPENCODE_CONSOLE_CLI", fake_cli(tmp_path, {"error": "not signed in"}, code=1))
    assert go.console_token() is None


def test_usage_only_key_falls_through_to_console(monkeypatch):
    monkeypatch.setattr(go, "read_go_key", lambda: "usage-only-key")
    monkeypatch.setattr(go, "console_token", lambda: "console-fixture")
    seen = []

    def request(url, key, body=None):
        seen.append((url, key))
        if url == go.USAGE_URL:
            return OK_USAGE
        if key == "usage-only-key":
            raise go.GoSubscriptionError("Go request failed (HTTP 403)", 403)
        return {"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"cost": 0, "opencode": {"billing_source": "go"}}}
    monkeypatch.setattr(go, "_request", request)
    assert go.complete({"messages": []}, "glm-5.3-flash")["choices"][0]["message"]["content"] == "ok"
    assert [k for u, k in seen if u == go.COMPLETIONS_URL] == ["usage-only-key", "console-fixture"]
    seen.clear()
    go.complete({"messages": []}, "glm-5.3-flash")          # refused key is skipped now
    assert {k for _, k in seen} == {"console-fixture"}


def test_quota_errors_do_not_fall_through(monkeypatch):
    monkeypatch.setattr(go, "read_go_key", lambda: "k1")
    monkeypatch.setattr(go, "console_token", lambda: "k2")

    def request(url, key, body=None):
        if url == go.USAGE_URL:
            return OK_USAGE
        raise go.GoSubscriptionError("Go request failed (HTTP 429)", 429)
    monkeypatch.setattr(go, "_request", request)
    with pytest.raises(go.GoSubscriptionError) as err:
        go.complete({"messages": []}, "glm-5.3-flash")
    assert err.value.status_code == 429


def test_nested_balance_billing_is_rejected(monkeypatch):
    monkeypatch.setattr(go, "read_go_key", lambda: None)
    monkeypatch.setattr(go, "console_token", lambda: "console-fixture")
    monkeypatch.setattr(go, "_request", lambda url, key, body=None: OK_USAGE if url == go.USAGE_URL else
                        {"choices": [{"message": {"content": "x"}}], "usage": {"opencode": {"billing_source": "balance"}}})
    with pytest.raises(go.GoSubscriptionError, match="non-subscription billing"):
        go.complete({"messages": []}, "glm-5.3-flash")
