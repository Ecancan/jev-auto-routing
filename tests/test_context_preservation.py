"""Every transport must hand the model the whole conversation."""
from unittest.mock import patch

from routewise import claude_worker, codex_subscription as codex

HISTORY = [
    {"role": "system", "content": "SYSTEM RULES"},
    {"role": "user", "content": "FIRST question"},
    {"role": "assistant", "content": "first answer"},
    {"role": "user", "content": "SECOND question"},
    {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "read", "arguments": '{"path": "a.txt"}'}}]},
    {"role": "tool", "tool_call_id": "c1", "content": "FILE CONTENT"},
]


def run_codex(messages):
    requests = {}

    class Server:
        usage = {}

        def request(self, method, params):
            requests[method] = params
            return {"account/read": {"account": {"type": "chatgpt"}},
                    "thread/start": {"thread": {"id": "t"}, "model": "gpt-x"},
                    "turn/start": {"turn": {"id": "u"}}}.get(method, {})

        def wait_turn(self):
            return {"completed": {"turn": {"id": "u", "items": [{"type": "agentMessage", "text": "ok"}]}},
                    "tool_calls": [], "agent_text": ""}

        def close(self):
            pass

    with patch.object(codex, "_Server", Server), patch.object(codex.shutil, "which", return_value="/x"):
        codex.complete({"messages": messages}, "gpt-x")
    return requests


def test_codex_replays_history_after_a_tool_result():
    requests = run_codex(HISTORY)
    items = requests["thread/inject_items"]["items"]
    assert [i["type"] for i in items] == ["message"] * 3 + ["function_call", "function_call_output"]
    assert items[0]["content"][0]["text"] == "FIRST question"
    assert items[1]["content"][0] == {"type": "output_text", "text": "first answer"}
    assert items[3]["arguments"] == '{"path": "a.txt"}'
    assert items[4] == {"type": "function_call_output", "call_id": "c1", "output": "FILE CONTENT"}
    assert requests["turn/start"]["input"] == []
    assert requests["thread/start"]["baseInstructions"] == "SYSTEM RULES"


def test_codex_latest_user_message_starts_the_turn():
    requests = run_codex(HISTORY + [{"role": "assistant", "content": "done"},
                                    {"role": "user", "content": [{"type": "text", "text": "THIRD"},
                                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]}])
    assert [i["type"] for i in requests["turn/start"]["input"]] == ["text", "image"]
    assert requests["turn/start"]["input"][0]["text"] == "THIRD"
    assert len(requests["thread/inject_items"]["items"]) == 6


def test_codex_patches_unpaired_calls_and_results():
    items = codex._history_items([
        {"role": "tool", "tool_call_id": "gone", "content": "orphan"},
        HISTORY[4],
        {"role": "user", "content": "next"},
    ])
    assert items[0]["role"] == "user" and "orphan" in items[0]["content"][0]["text"]
    assert [i["type"] for i in items[1:]] == ["function_call", "function_call_output", "message"]


def test_claude_fresh_session_gets_everything():
    out = claude_worker.render(HISTORY, 0, 400000)
    for needle in ("SYSTEM RULES", "FIRST question", "first answer", "SECOND question", "a.txt", "FILE CONTENT"):
        assert needle in out


def test_claude_over_limit_shortens_tool_output_before_dropping_messages():
    messages = HISTORY[:5] + [{"role": "tool", "tool_call_id": "c1", "content": "x" * 50000},
                              {"role": "user", "content": "LATEST"}]
    out = claude_worker.render(messages, 0, 10000)
    assert len(out) <= 10000
    for needle in ("SYSTEM RULES", "FIRST question", "first answer", "SECOND question", "LATEST"):
        assert needle in out


def test_claude_very_long_history_keeps_system_first_request_and_latest():
    messages = HISTORY[:2] + [{"role": "assistant", "content": "filler %d " % i + "y" * 500}
                              for i in range(100)] + [{"role": "user", "content": "LATEST"}]
    out = claude_worker.render(messages, 0, 8000)
    assert len(out) <= 8000
    for needle in ("SYSTEM RULES", "FIRST question", "filler 99 ", "LATEST", "earlier messages omitted"):
        assert needle in out
    assert "filler 0 " not in out


def test_claude_fingerprint_ignores_system_and_appended_context():
    base = [{"role": "user", "content": "q" * 300}]
    assert claude_worker._fingerprint(base) == claude_worker._fingerprint(
        [{"role": "system", "content": "new date"}, {"role": "user", "content": "q" * 300 + " extra"}])
    assert claude_worker._fingerprint(base) != claude_worker._fingerprint(
        [{"role": "user", "content": "summary of earlier turns"}])
