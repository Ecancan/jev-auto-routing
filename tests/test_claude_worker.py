"""Claude Code worker: delegation policy, session steering, failover."""
import json
import os
import stat
import sys

import pytest

from routewise import claude_worker as cw
from routewise import proxy

FAKE = r'''#!{py}
import json, os, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
log = os.environ["FAKE_LOG"]
open(log, "a").write(json.dumps({{"args": args, "prompt": prompt, "cwd": os.getcwd(),
    "env_key": os.environ.get("ANTHROPIC_API_KEY")}}) + "\n")
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "notlogged":
    print(json.dumps({{"is_error": True, "result": "Not logged in - please run /login"}})); sys.exit(1)
if mode == "limit":
    print(json.dumps({{"is_error": True, "result": "Claude usage limit reached"}})); sys.exit(1)
sid = args[args.index("--resume") + 1] if "--resume" in args else "sess-1"
print(json.dumps({{"type": "result", "is_error": False, "result": "DONE: " + prompt.strip().splitlines()[-1],
    "session_id": sid, "num_turns": 3,
    "usage": {{"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 2}}}}))
'''


@pytest.fixture
def worker(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text(FAKE.format(py=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    monkeypatch.setattr(cw.paths, "var_dir", lambda: tmp_path / "var")
    cfg = {"routes": {"subscription": [{"provider": "openai-codex", "model": "gpt-x"}],
                      "budget": {"provider": "openrouter", "model": "m"}, "premium": {}},
           "claude_worker": {"enabled": True, "binary": str(exe), "workdir": str(tmp_path / "ws")}}
    calls = lambda: [json.loads(line) for line in log.read_text().splitlines()]
    return cfg, calls


def msgs(*pairs):
    return [{"role": r, "content": t} for r, t in pairs]


def test_policy_workload_difficulty_and_disabled(worker):
    cfg, _ = worker
    hard = {"route": "subscription", "provider": "openai-codex", "model": "gpt-x", "workload": "coding", "difficulty": "hard"}
    assert cw.wants(cfg, hard)
    assert not cw.wants(cfg, {**hard, "workload": "multilingual"})
    assert not cw.wants(cfg, {**hard, "difficulty": "simple"})
    assert not cw.wants(cfg, {**hard, "provider": "claude-code"})
    assert not cw.wants(cfg, {**hard, "route": "budget", "reason": "all_subscriptions_unavailable"})
    cfg["claude_worker"]["enabled"] = False
    assert not cw.wants(cfg, hard)
    assert not cw.wants({"routes": cfg["routes"]}, hard)


def test_missing_binary_means_no_delegation(worker):
    cfg, _ = worker
    cfg["claude_worker"]["binary"] = "/nonexistent/claude"
    assert not cw.wants(cfg, {"workload": "coding", "difficulty": "hard", "provider": "openai-codex"})


def test_delegate_keeps_original_as_failover_chain(worker):
    cfg, _ = worker
    d = {"route": "subscription", "provider": "openai-codex", "model": "gpt-x", "reason": "jev",
         "workload": "coding", "difficulty": "hard"}
    out = proxy.delegate_to_claude_worker(d, cfg)
    assert out["provider"] == "claude-code" and out["route"] == "subscription"
    assert out["model_reason"] == "claude_worker_delegate"
    assert [c["provider"] for c in out["alternatives"]] == ["openai-codex"]
    pool_d = {**d, "alternatives": [{"provider": "anthropic", "model": "a"}, {"provider": "opencode-go", "model": "g"}]}
    out = proxy.delegate_to_claude_worker(pool_d, cfg)
    assert [c["provider"] for c in out["alternatives"]] == ["openai-codex", "anthropic", "opencode-go"]


def test_first_turn_runs_in_workspace_without_api_key(worker, tmp_path):
    cfg, calls = worker
    result = cw.complete({"messages": msgs(("user", "fix the bug"))}, "claude-code", "s1", cfg)
    msg = result["choices"][0]
    assert msg["message"]["content"] == "DONE: USER: fix the bug"
    assert "tool_calls" not in msg["message"] and msg["finish_reason"] == "stop"
    assert result["usage"] == {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17}
    call = calls()[0]
    assert call["cwd"] == str((tmp_path / "ws").resolve()) and call["env_key"] is None
    assert "--resume" not in call["args"] and "-p" in call["args"]
    assert "--disallowedTools" in call["args"] and "Bash(sudo:*)" in call["args"][call["args"].index("--disallowedTools") + 1]


def test_followup_resumes_and_sends_only_new_messages(worker):
    cfg, calls = worker
    first = msgs(("system", "sys"), ("user", "write a parser"))
    r1 = cw.complete({"messages": first}, "claude-code", "s2", cfg)
    # another model answered in between (e.g. Jev switched provider), then user steers again
    history = first + [r1["choices"][0]["message"],
                       {"role": "user", "content": "now add tests"}]
    cw.complete({"messages": history}, "claude-code", "s2", cfg)
    second = calls()[1]
    assert second["args"][second["args"].index("--resume") + 1] == "sess-1"
    assert "now add tests" in second["prompt"] and "write a parser" not in second["prompt"]
    # history shrank (harness compaction): start a fresh session instead of mis-slicing
    cw.complete({"messages": msgs(("user", "new topic"))}, "claude-code", "s2", cfg)
    assert "--resume" not in calls()[2]["args"]


def test_other_model_turns_are_included_as_context(worker):
    cfg, calls = worker
    history = msgs(("user", "plan it"), ("assistant", "plan from other model"), ("user", "implement it"))
    cw.complete({"messages": history}, "claude-code", "s3", cfg)
    prompt = calls()[0]["prompt"]
    assert "plan from other model" in prompt and prompt.rstrip().endswith("USER: implement it")


@pytest.mark.parametrize("mode,code", [("notlogged", 401), ("limit", 429)])
def test_failures_are_classified_without_leaking_text(worker, monkeypatch, mode, code):
    cfg, _ = worker
    monkeypatch.setenv("FAKE_MODE", mode)
    with pytest.raises(cw.ClaudeWorkerError) as err:
        cw.complete({"messages": msgs(("user", "hi"))}, "claude-code", "s4", cfg)
    assert err.value.status_code == code and "login" not in str(err.value).lower()
    # The operator-only detail names the cause for the dashboard's error modal.
    assert "status %s" % code in err.value.detail and "error:" in err.value.detail


def test_timeout_maps_to_504(worker):
    cfg, _ = worker
    cfg["claude_worker"]["timeout_seconds"] = 0.001
    with pytest.raises(cw.ClaudeWorkerError) as err:
        cw.complete({"messages": msgs(("user", "hi"))}, "claude-code", "s5", cfg)
    assert err.value.status_code == 504


def test_subscription_payload_roundtrip(worker):
    cfg, _ = worker
    result = cw.complete({"messages": msgs(("user", "x"))}, "claude-code", "s6", cfg)
    payload = proxy.subscription_payload(result)
    assert payload["model"] == "auto" and payload["choices"][0]["message"]["content"].startswith("DONE")
    chunks = list(proxy.stream_chunks(payload))
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


def test_full_permission_mode_passes_no_tool_flags(worker):
    cfg, calls = worker
    cfg["claude_worker"].update(permission_mode="bypassPermissions", allowed_tools=[], disallowed_tools=[])
    cw.complete({"messages": msgs(("user", "x"))}, "claude-code", "s7", cfg)
    args = calls()[0]["args"]
    assert args[args.index("--permission-mode") + 1] == "bypassPermissions"
    assert "--allowedTools" not in args and "--disallowedTools" not in args


def test_example_routes_keep_worker_disabled():
    from routewise import management, paths
    cfg = json.loads(paths.routes_example().read_text())
    assert cfg["claude_worker"]["enabled"] is False
    management.validate(cfg)


def test_heartbeat_keeps_stream_alive_and_reuses_headers(monkeypatch):
    import io, time as _t
    h = object.__new__(proxy.Handler)
    h.wfile = io.BytesIO()
    sent = []
    h.send_response = lambda code: sent.append(code)
    h.send_header = lambda *a: None
    h.end_headers = lambda: None
    h.HEARTBEAT_SECONDS = 0.05
    with h.heartbeat({"stream": True}):
        _t.sleep(0.5)
    beats = h.wfile.getvalue().count(b"chat.completion.chunk")
    assert sent == [200] and beats >= 2
    h.open_sse()                      # second writer must not resend headers
    assert sent == [200]
    h2 = object.__new__(proxy.Handler)
    h2.wfile = io.BytesIO()
    with h2.heartbeat({"stream": False}):
        pass
    assert h2.wfile.getvalue() == b"" and not h2.sse_open


def test_identical_retry_reuses_result_without_rerunning(worker):
    cfg, calls = worker
    body = {"messages": msgs(("user", "long task"))}
    first = cw.complete(body, "claude-code", "retry1", cfg)
    again = cw.complete(body, "claude-code", "retry1", cfg)
    assert len(calls()) == 1
    assert again["choices"] == first["choices"] and again["id"] != first["id"]


def test_retry_while_running_attaches_to_same_job(worker, monkeypatch):
    import threading as th
    cfg, calls = worker
    gate = th.Event()
    real = cw._run
    def slow(*a):
        gate.wait(5)
        return real(*a)
    monkeypatch.setattr(cw, "_run", slow)
    body = {"messages": msgs(("user", "attach me"))}
    out = []
    t1 = th.Thread(target=lambda: out.append(cw.complete(body, "claude-code", "retry2", cfg)))
    t2 = th.Thread(target=lambda: out.append(cw.complete(body, "claude-code", "retry2", cfg)))
    t1.start(); import time as _t; _t.sleep(0.1); t2.start(); _t.sleep(0.1); gate.set(); t1.join(); t2.join()
    assert len(out) == 2 and len(calls()) == 1


def test_failures_are_not_cached(worker, monkeypatch):
    cfg, calls = worker
    body = {"messages": msgs(("user", "flaky"))}
    monkeypatch.setenv("FAKE_MODE", "limit")
    with pytest.raises(cw.ClaudeWorkerError):
        cw.complete(body, "claude-code", "retry3", cfg)
    monkeypatch.setenv("FAKE_MODE", "ok")
    assert cw.complete(body, "claude-code", "retry3", cfg)["choices"][0]["message"]["content"].startswith("DONE")
    assert len(calls()) == 2


def test_replaced_history_of_same_length_starts_fresh_session(worker):
    cfg, calls = worker
    r1 = cw.complete({"messages": msgs(("user", "write a parser"))}, "claude-code", "s9", cfg)
    cw.complete({"messages": msgs(("user", "summary of earlier work")) + [r1["choices"][0]["message"],
                 {"role": "user", "content": "continue"}]}, "claude-code", "s9", cfg)
    second = calls()[1]
    assert "--resume" not in second["args"] and "summary of earlier work" in second["prompt"]


def test_resume_does_not_skip_a_message_when_the_reply_was_lost(worker):
    cfg, calls = worker
    first = msgs(("user", "write a parser"))
    cw.complete({"messages": first}, "claude-code", "s10", cfg)
    cw.complete({"messages": first + msgs(("user", "are you there"))}, "claude-code", "s10", cfg)
    assert "are you there" in calls()[1]["prompt"] and "--resume" in calls()[1]["args"]
