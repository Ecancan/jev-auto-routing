"""Standalone Go contract; credentials below are synthetic test fixtures."""
import json

import pytest

from jev_router import go_subscription as go


def test_only_provider_scoped_go_auth(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    path = tmp_path / "opencode" / "auth.json"
    path.parent.mkdir()
    path.write_text(json.dumps({
        "google": {"type": "api", "key": "google-fixture"},
        "opencode": {"type": "api", "key": "zen-fixture"},
        "api_key": "unscoped-fixture",
    }))
    assert go.read_go_key() is None
    path.write_text(json.dumps({"opencode-go": {"type": "api", "key": "go-fixture"}}))
    assert go.read_go_key() == "go-fixture"
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "explicit-go-fixture")
    assert go.read_go_key() == "explicit-go-fixture"


def test_complete_preserves_tools_and_checks_entitlement(monkeypatch):
    monkeypatch.setattr(go, "read_go_key", lambda: "go-fixture")
    calls = []
    tool_call = {"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
    result = {"object": "chat.completion", "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [tool_call]}, "finish_reason": "tool_calls"}], "opencode": {"billing_source": "go"}}
    mock_request = []
    def request_side_effect(url, key, body=None):
        mock_request.append((url, key, body))
        if url == go.USAGE_URL:
            return {"usage": {"rolling": {"status": "ok", "percent": 0}, "weekly": {"status": "ok", "percent": 0}, "monthly": {"status": "ok", "percent": 0}}}
        return result
    monkeypatch.setattr(go, "_request", request_side_effect)
    body = {"messages": [{"role": "assistant", "content": None, "tool_calls": [tool_call]}, {"role": "tool", "tool_call_id": "call_1", "content": "found"}], "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}], "tool_choice": "auto", "parallel_tool_calls": True, "stream": True}
    original = json.loads(json.dumps(body))
    assert go.complete(body, "opencode-go/kimi-k3") == result
    assert body == original
    assert [c[0] for c in mock_request] == [go.USAGE_URL, go.COMPLETIONS_URL]
    def test_requires_prefix_or_bare_go_model():

        with pytest.raises(go.GoSubscriptionError, match="Expected a Go model ID"):
            go.complete({"messages": []}, "opencode-go/")
        with pytest.raises(go.GoSubscriptionError, match="Expected a Go model ID"):
            go.complete({"messages": []}, "kimi/k3")
        # ok
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(go, "read_go_key", lambda: "key")
        monkeypatch.setattr(go, "_request", lambda url, key, body=None: {"usage": {"rolling": {"status": "ok", "percent": 0}, "weekly": {"status": "ok", "percent": 0}, "monthly": {"status": "ok", "percent": 0}}} if url == go.USAGE_URL else {"object": "chat.completion", "choices": [], "opencode": {"billing_source": "go"}})
        # prefix is stripped
        go.complete({"messages": []}, "opencode-go/kimi-k3")
        # bare go model ID works
        go.complete({"messages": []}, "kimi-k3")
        monkeypatch.undo()
    
    
def test_no_redirects_on_credential():
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(go, "read_go_key", lambda: "key")
        with pytest.raises(go.GoSubscriptionError, match="Unapproved Go endpoint"):
            go._request("https://other.site", "key")
        # Allowed endpoints
        usage = {"usage": {"rolling": {"status": "ok", "percent": 0}, "weekly": {"status": "ok", "percent": 0}, "monthly": {"status": "ok", "percent": 0}}}
        completions = {"object": "chat.completion", "choices": [], "opencode": {"billing_source": "go"}}
        calls = []
        def patched_request(url, key, body=None):
            calls.append((url, key, body))
            if url == go.USAGE_URL:
                return usage
            return completions
        monkeypatch.setattr(go, "_request", patched_request)
        assert go._request(go.USAGE_URL, "key") == usage
        monkeypatch.undo()
    
    
def test_go_billing_source_validation():
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(go, "read_go_key", lambda: "key")
        # Valid go billing source
        completions_go = {"object": "chat.completion", "choices": [{"message": {"role": "assistant", "content": "ok"}}], "opencode": {"billing_source": "go"}}
        monkeypatch.setattr(go, "_request", lambda url, key, body=None: {"usage": {"rolling": {"status": "ok", "percent": 0}, "weekly": {"status": "ok", "percent": 0}, "monthly": {"status": "ok", "percent": 0}}} if url == go.USAGE_URL else completions_go)
        assert go.complete({"messages": []}, "kimi-k3")
        # go-plus passes
        completions_go_plus = {"object": "chat.completion", "choices": [{"message": {"role": "assistant", "content": "ok"}}], "opencode": {"billing_source": "go-plus"}}
        monkeypatch.setattr(go, "_request", lambda url, key, body=None: {"usage": {"rolling": {"status": "ok", "percent": 0}, "weekly": {"status": "ok", "percent": 0}, "monthly": {"status": "ok", "percent": 0}}} if url == go.USAGE_URL else completions_go_plus)
        assert go.complete({"messages": []}, "kimi-k3")
        # Invalid balance billing source raises
        completions_balance = {"object": "chat.completion", "choices": [], "opencode": {"billing_source": "balance"}}
        monkeypatch.setattr(go, "_request", lambda url, key, body=None: {"usage": {"rolling": {"status": "ok", "percent": 0}, "weekly": {"status": "ok", "percent": 0}, "monthly": {"status": "ok", "percent": 0}}} if url == go.USAGE_URL else completions_balance)
        with pytest.raises(go.GoSubscriptionError, match="Go response reported non-subscription billing"):
            go.complete({"messages": []}, "kimi-k3")
        # byok fails
        completions_byok = {"object": "chat.completion", "choices": [], "opencode": {"billing_source": "byok"}}
        monkeypatch.setattr(go, "_request", lambda url, key, body=None: {"usage": {"rolling": {"status": "ok", "percent": 0}, "weekly": {"status": "ok", "percent": 0}, "monthly": {"status": "ok", "percent": 0}}} if url == go.USAGE_URL else completions_byok)
        with pytest.raises(go.GoSubscriptionError, match="Go response reported non-subscription billing"):
            go.complete({"messages": []}, "kimi-k3")
        monkeypatch.undo()
    
    
def test_usage_allowance_checks():
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(go, "read_go_key", lambda: "key")
        # percent missing
        monkeypatch.setattr(go, "_request", lambda url, key, body=None: {"usage": {"rolling": {"status": "ok"}}})
        with pytest.raises(go.GoSubscriptionError, match="Go allowance unavailable or exhausted"):
            go.complete({"messages": []}, "kimi-k3")
        # status != ok
        monkeypatch.setattr(go, "_request", lambda url, key, body=None: {"usage": {"rolling": {"status": "rate-limited", "percent": 100}}})
        with pytest.raises(go.GoSubscriptionError, match="Go allowance unavailable or exhausted"):
            go.complete({"messages": []}, "kimi-k3")
        # percent >= 100
        monkeypatch.setattr(go, "_request", lambda url, key, body=None: {"usage": {"rolling": {"status": "ok", "percent": 100}}})
        with pytest.raises(go.GoSubscriptionError, match="Go allowance unavailable or exhausted"):
            go.complete({"messages": []}, "kimi-k3")
        monkeypatch.undo()
