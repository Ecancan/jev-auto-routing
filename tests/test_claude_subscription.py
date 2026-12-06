"""Safety contract for the unsupported standalone Claude subscription route."""

import pytest


def test_complete_fails_with_actionable_policy_error():
    from jev_router.claude_subscription import (
        ClaudeSubscriptionUnsupportedError,
        complete,
    )

    with pytest.raises(ClaudeSubscriptionUnsupportedError) as caught:
        complete({"messages": [{"role": "user", "content": "hello"}]}, "sonnet")

    assert isinstance(caught.value, RuntimeError)
    message = str(caught.value)
    assert "unsupported" in message.lower()
    assert "unmodified Claude Code" in message
    assert "Claude Agent" in message
    assert "https://code.claude.com/docs/en/legal-and-compliance" in message
    assert "no metered fallback" in message.lower()


@pytest.mark.parametrize("model", ["sonnet", "opus", "claude-sonnet-4", ""])
@pytest.mark.parametrize("stream", [False, True])
def test_rejection_preserves_tool_payload_without_side_effects(monkeypatch, model, stream):
    import copy
    import builtins
    import io
    import os
    import pathlib
    import socket
    import subprocess

    from jev_router.claude_subscription import (
        ClaudeSubscriptionUnsupportedError,
        complete,
    )

    body = {
        "messages": [
            {"role": "user", "content": "private prompt"},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_1", "type": "function", "function": {
                    "name": "lookup", "arguments": '{"key":"value"}'}}
            ]},
            {"role": "tool", "tool_call_id": "call_1", "content": "result"},
        ],
        "tools": [{"type": "function", "function": {
            "name": "lookup", "parameters": {"type": "object"}}}],
        "tool_choice": "required",
        "parallel_tool_calls": True,
        "stream": stream,
    }
    original = copy.deepcopy(body)

    def forbidden(*args, **kwargs):
        raise AssertionError("Subscription rejection attempted external I/O")

    # Even configured credentials must not enable paid inference or token reuse.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-real-key")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "test-not-a-real-token")
    with monkeypatch.context() as guard:
        for owner, name in [
            (builtins, "open"), (io, "open"), (pathlib.Path, "open"),
            (socket, "socket"), (socket, "create_connection"),
            (subprocess, "Popen"), (os, "system"),
        ]:
            guard.setattr(owner, name, forbidden)
        with pytest.raises(ClaudeSubscriptionUnsupportedError) as caught:
            complete(body, model)

    assert body == original
    assert "private prompt" not in str(caught.value)
    assert "test-not-a-real" not in str(caught.value)


def test_rejection_does_not_inspect_untrusted_payload_or_model():
    from jev_router.claude_subscription import (
        ClaudeSubscriptionUnsupportedError,
        complete,
    )

    class Unreadable:
        def __str__(self):
            raise AssertionError("Request data must not appear in the error")

        def get(self, *args):
            raise AssertionError("Unsupported requests must not be converted")

    with pytest.raises(ClaudeSubscriptionUnsupportedError):
        complete(Unreadable(), "any-model-name")


if __name__ == "__main__":
    import sys
    import subprocess
    print("Testing imported rejection and Python 3.9 guard")
    sys.exit(subprocess.call([sys.executable, "-m", "pytest", __file__]))
