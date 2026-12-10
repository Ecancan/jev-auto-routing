import io
import json
import unittest
from unittest.mock import patch

from routewise import proxy, router
from routewise import claude_usage, go_subscription


def _hermes_agent_available() -> bool:
    """These tests cover the real account-limit adapter, which lives in Hermes.

    The package itself must import on a bare interpreter, so the suite skips
    instead of failing when Hermes's dependency closure is not on the path.
    """
    try:
        import agent.account_usage  # noqa: F401
    except Exception:
        return False
    return True


HERMES_AGENT = _hermes_agent_available()


class ProxyTests(unittest.TestCase):
    def setUp(self):
        # These cover the legacy single-route path; the pool path has PoolProxyTests below.
        self.cfg = {**router.read_config(), "routing_mode": "legacy"}

    def test_session_affinity_and_tool_followup_do_not_reclassify(self):
        states = {}
        calls = []
        def decide(prompt, sid, cfg, state, key, credits_checker, usage_sink=None, decision_chat_fn=None):
            calls.append(prompt)
            state[sid] = {"route": "budget", "task": prompt}
            return {"route": "budget", "provider": "openrouter", "model": "deepseek/deepseek-v3.2", "reason": "jev"}
        body = {"model": "auto", "messages": [{"role": "user", "content": "First turn"}]}
        with patch.object(router, "resolve", side_effect=decide), patch.object(proxy, "select_upstream", return_value=("deepseek/deepseek-v3.2", "mock")):
            a = proxy.choose_route(body, {}, states, self.cfg, "key")
            body["messages"] += [{"role": "assistant", "tool_calls": [{"id": "c1"}]},
                                 {"role": "tool", "tool_call_id": "c1", "content": "result"}]
            self.assertEqual(proxy.choose_route(body, {}, states, self.cfg, "key"), a)
            body["messages"].append({"role": "user", "content": "Second turn"})
            proxy.choose_route(body, {}, states, self.cfg, "key")
        self.assertEqual(calls, ["First turn", "Second turn"])
        self.assertEqual(len(states), 1)

    def test_image_only_uses_subscription_without_jev(self):
        body = {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,a"}}]}]}
        with patch.object(router, "resolve", side_effect=AssertionError("should not classify")):
            decision = proxy.choose_route(body, {}, {}, self.cfg, "key")
        self.assertEqual(decision["route"], "subscription")

    def test_codex_tool_call_converts_to_openai_completion_and_sse(self):
        from types import SimpleNamespace as N
        tool = N(id="call_1", function=N(name="write_file", arguments='{"path":"a"}'))
        result = N(choices=[N(message=N(content=None, tool_calls=[tool]), finish_reason="tool_calls")],
                   usage=N(prompt_tokens=12, completion_tokens=5, total_tokens=17))
        payload = proxy.subscription_payload(result)
        self.assertEqual(payload["model"], "auto")
        self.assertEqual(payload["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "write_file")
        chunks = list(proxy.stream_chunks(payload))
        self.assertEqual(chunks[1]["choices"][0]["delta"]["tool_calls"][0]["index"], 0)
        self.assertEqual(chunks[-1]["choices"][0]["finish_reason"], "tool_calls")

    def test_explicit_session_header_is_used(self):
        body = {"messages": [{"role": "user", "content": "a"}]}
        self.assertEqual(proxy.session_key(body, {"X-Routewise-Session": "distinct"}), "distinct")

    def test_run_subscription_fails_over_on_quota_error(self):
        cfg = {**self.cfg, "routes": {**self.cfg["routes"], "subscription": [
            {"provider": "openai-codex", "model": "gpt-5-codex", "credential": "openai-codex"},
            {"provider": "opencode-console", "model": "opencode-go/kimi-k3.1-pro", "credential": "opencode-go"},
        ]}}
        handler = proxy.Handler.__new__(proxy.Handler)
        handler.cfg = cfg
        decision = {"route": "subscription", "provider": "openai-codex", "model": "gpt-5-codex",
                    "reason": "jev", "workload": "coding"}
        body = {"messages": [{"role": "user", "content": "hi"}]}

        class Quota(Exception):
            status_code = 402

        from types import SimpleNamespace as N
        ok_result = N(choices=[N(message=N(content="hello", tool_calls=None), finish_reason="stop")],
                      usage=N(prompt_tokens=1, completion_tokens=1, total_tokens=2))
        with patch.object(proxy, "codex_completion", side_effect=Quota()), \
             patch.object(proxy, "subscription_completion", return_value=ok_result) as sub_mock, \
             patch.object(proxy, "record_event"), \
             patch.object(proxy.auth_health, "record_failure") as record_failure_mock:
            payload = handler.run_subscription(body, decision, "sid1")
        self.assertEqual(payload["choices"][0]["message"]["content"], "hello")
        sub_mock.assert_called_once_with("opencode-console", "opencode-go/kimi-k3.1-pro", body)
        record_failure_mock.assert_called_once_with("openai-codex", backoff=900)

    def test_run_subscription_degrades_to_budget_when_all_exhausted(self):
        cfg = {**self.cfg, "routes": {**self.cfg["routes"], "subscription": [
            {"provider": "openai-codex", "model": "gpt-5-codex", "credential": "openai-codex"},
        ]}}
        handler = proxy.Handler.__new__(proxy.Handler)
        handler.cfg = cfg
        decision = {"route": "subscription", "provider": "openai-codex", "model": "gpt-5-codex",
                    "reason": "jev", "workload": "coding"}
        body = {"messages": [{"role": "user", "content": "hi"}]}

        class RateLimited(Exception):
            status_code = 429

        with patch.object(proxy, "codex_completion", side_effect=RateLimited()), \
             patch.object(proxy, "record_event"), \
             patch.object(proxy.auth_health, "record_failure") as record_failure_mock, \
             patch.object(proxy.Handler, "openrouter", return_value=None) as openrouter_mock:
            payload = handler.run_subscription(body, decision, "sid2")
        self.assertIsNone(payload)
        openrouter_mock.assert_called_once()
        degraded_decision = openrouter_mock.call_args.args[1]
        self.assertEqual(degraded_decision["route"], "budget")
        self.assertEqual(degraded_decision["provider"], cfg["routes"]["budget"]["provider"])
        record_failure_mock.assert_called_once_with("openai-codex", backoff=900)


POOL_MATRIX = [
    {"provider": "openai-codex", "model": "gpt-a", "available": True, "quota_cost": 0.7,
     "quality": {"coding": 0.96, "general": 0.9}},
    {"provider": "anthropic", "model": "claude-a", "available": True, "quota_cost": 0.7,
     "quality": {"coding": 0.95, "general": 0.9}},
    {"provider": "opencode-console", "model": "opencode-go/oc-a", "available": True, "quota_cost": 0.5,
     "quality": {"coding": 0.90, "general": 0.8}},
]


class PoolProxyTests(unittest.TestCase):
    """Pool routing with every network/disk dependency mocked."""

    def setUp(self):
        from routewise import pool
        pool._RECENT.clear()
        base = router.read_config()
        # Machine-independent: the fixture matrix uses these three providers whatever routes.json says.
        self.cfg = {**base, "routing_mode": "subscription_pool", "claude_worker": {"enabled": False},
                    "pool": {**(base.get("pool") or {}), "target_share": {
                        "openai-codex": 1 / 3, "anthropic": 1 / 3, "opencode-console": 1 / 3}}}
        self.resolve = lambda prompt, sid, cfg, state, key, **kw: (
            state.__setitem__(sid, {"route": "subscription", "task": prompt}) or
            {"route": "subscription", "provider": "openai-codex", "model": "x", "workload": "coding",
             "difficulty": "hard", "reason": "jev", "session": sid})

    def _patches(self, usage_rows, picked=None):
        import contextlib
        stack = contextlib.ExitStack()
        stack.enter_context(patch.object(proxy, "matrix_rows", return_value=POOL_MATRIX))
        stack.enter_context(patch.object(proxy.ledger, "usage_rows", return_value=usage_rows))
        stack.enter_context(patch.object(proxy, "real_limits", return_value={}))
        stack.enter_context(patch.object(proxy.auth_health, "load", return_value={}))
        stack.enter_context(patch.object(proxy.router, "resolve", side_effect=self.resolve))
        stack.enter_context(patch.object(proxy, "record_event"))
        select = (lambda prompt, choices, cfg, key, fallback, **kw: (picked or fallback, "jev_model"))
        stack.enter_context(patch.object(proxy.router, "select_candidate", side_effect=select))
        return stack

    def test_overused_codex_is_ranked_behind_other_subscriptions(self):
        import time as _t
        now = _t.time()
        heavy_codex = [(now - 60, "openai-codex", "gpt-a", 200000, 20000)] * 5
        body = {"messages": [{"role": "user", "content": "refactor this module"}]}
        with self._patches(heavy_codex):
            decision = proxy.choose_route(body, {}, {}, self.cfg, "key", sid="s1")
        self.assertEqual(decision["route"], "subscription")
        self.assertNotEqual(decision["provider"], "openai-codex")
        self.assertEqual(decision["alternatives"][0]["provider"], decision["provider"])
        self.assertIn("openai-codex", [a["provider"] for a in decision["alternatives"]])

    def test_jev_choice_from_shortlist_is_honoured(self):
        body = {"messages": [{"role": "user", "content": "write a poem"}]}
        with self._patches([], picked="opencode-console::opencode-go/oc-a"):
            decision = proxy.choose_route(body, {}, {}, self.cfg, "key", sid="s2")
        self.assertEqual((decision["provider"], decision["model"]), ("opencode-console", "opencode-go/oc-a"))
        self.assertEqual(decision["model_reason"], "jev_model")

    def test_every_new_prompt_is_redecided_but_tool_followups_are_not(self):
        states = {}
        body = {"messages": [{"role": "user", "content": "first"}]}
        with self._patches([]) as _, patch.object(proxy, "pool_select", wraps=proxy.pool_select) as spy:
            first = proxy.choose_route(body, {}, states, self.cfg, "key", sid="s3")
            body["messages"] += [{"role": "assistant", "tool_calls": [{"id": "c1"}]},
                                 {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
            self.assertEqual(proxy.choose_route(body, {}, states, self.cfg, "key", sid="s3"), first)
            body["messages"].append({"role": "user", "content": "second, same task"})
            proxy.choose_route(body, {}, states, self.cfg, "key", sid="s3")
        self.assertEqual(spy.call_count, 2)

    def test_all_subscriptions_down_falls_back_to_openrouter(self):
        body = {"messages": [{"role": "user", "content": "hi"}]}
        with self._patches([]), patch.object(proxy.auth_health, "is_available", return_value=False), \
             patch.object(proxy, "select_upstream", return_value=("deepseek/deepseek-v3.2", "mock")):
            decision = proxy.choose_route(body, {}, {}, self.cfg, "key", sid="s4")
        self.assertEqual(decision["provider"], "openrouter")
        self.assertEqual(decision["reason"], "all_subscriptions_unavailable")

    def _worker_cfg(self, **extra):
        return {**self.cfg, "claude_worker": {"enabled": True, "binary": "/bin/true", **extra}}

    def test_failover_moves_to_a_different_subscription(self):
        """A Claude row runs on the Claude Code worker; its quota error benches the
        worker credential, skips the other Claude rows and records why."""
        handler = proxy.Handler.__new__(proxy.Handler)
        handler.cfg = self._worker_cfg()
        decision = {"route": "subscription", "provider": "anthropic", "model": "claude-a", "reason": "jev",
                    "workload": "coding", "alternatives": [
                        {"provider": "anthropic", "model": "claude-a"},
                        {"provider": "anthropic", "model": "claude-b"},
                        {"provider": "opencode-console", "model": "opencode-go/oc-a"}]}
        body = {"messages": [{"role": "user", "content": "hi"}]}

        class Limited(Exception):
            status_code = 429

            def __str__(self):
                return "usage limit reached, resets in 2h 5m"

        from types import SimpleNamespace as N
        ok = N(choices=[N(message=N(content="done", tool_calls=None), finish_reason="stop")],
               usage=N(prompt_tokens=1, completion_tokens=1, total_tokens=2))
        worker_calls, calls = [], []

        def complete(provider, model, _body):
            calls.append((provider, model))
            return ok
        with patch.object(proxy, "subscription_completion", side_effect=complete), \
             patch.object(proxy.claude_worker, "complete",
                          side_effect=lambda b, m, s, c: worker_calls.append(m) or (_ for _ in ()).throw(Limited())), \
             patch.object(proxy, "record_event") as record, \
             patch.object(proxy.auth_health, "record_failure") as failure:
            payload = handler.run_subscription(body, decision, "sid")
        self.assertEqual(payload["choices"][0]["message"]["content"], "done")
        self.assertEqual(worker_calls, ["claude-a"])
        self.assertEqual(calls, [("opencode-console", "opencode-go/oc-a")])
        failure.assert_called_once_with("claude-code", backoff=2 * 3600 + 5 * 60)
        error = record.call_args_list[0]
        self.assertEqual(error.args[2], "claude-code")
        self.assertIn("usage limit reached", error.kwargs["error_detail"])
        self.assertIn("failed over to opencode-console/opencode-go/oc-a", error.kwargs["error_detail"])

    def test_claude_rows_never_hit_the_unsupported_stub_without_a_worker(self):
        """No worker: Claude rows are not offered by the pool at all."""
        body = {"messages": [{"role": "user", "content": "write a poem"}]}
        with self._patches([], picked="anthropic::claude-a"):
            decision = proxy.choose_route(body, {}, {}, self.cfg, "key", sid="s5")
        self.assertNotEqual(decision["provider"], "anthropic")
        self.assertNotIn("anthropic", [a["provider"] for a in decision["alternatives"]])

    def test_claude_pick_is_served_by_claude_code_with_the_chosen_model(self):
        body = {"messages": [{"role": "user", "content": "write a poem"}]}
        with self._patches([], picked="anthropic::claude-a"):
            decision = proxy.choose_route(body, {}, {}, self._worker_cfg(), "key", sid="s6")
        self.assertEqual((decision["provider"], decision["model"]), ("claude-code", "claude-a"))
        self.assertNotIn("anthropic", [a["provider"] for a in decision["alternatives"]])

    def test_tool_requests_only_reach_claude_when_the_worker_policy_delegates(self):
        light = {**self.resolve("x", "s", {}, {}, "k")}
        cfg = self._worker_cfg(workloads=["coding"], min_difficulty="hard")
        self.assertFalse(proxy.claude_pool_ok(cfg, {**light, "workload": "general"}, tools_required=True))
        self.assertTrue(proxy.claude_pool_ok(cfg, {**light, "workload": "coding", "difficulty": "hard"},
                                             tools_required=True))
        self.assertTrue(proxy.claude_pool_ok(cfg, {**light, "workload": "general"}, tools_required=False))
        self.assertTrue(proxy.claude_pool_ok(self._worker_cfg(pool_with_tools=True),
                                             {**light, "workload": "general"}, tools_required=True))

    def test_anthropic_direct_keeps_claude_rows_on_the_anthropic_transport(self):
        cfg = {**self.cfg, "anthropic_direct": True}  # worker off: no worker-policy delegation on top
        body = {"messages": [{"role": "user", "content": "write a poem"}], "tools": [{"type": "function"}]}
        with self._patches([], picked="anthropic::claude-a"):
            decision = proxy.choose_route(body, {}, {}, cfg, "key", sid="s8")
        self.assertEqual((decision["provider"], decision["model"]), ("anthropic", "claude-a"))

    def test_anthropic_rows_fail_over_without_calling_the_stub_when_direct_is_off(self):
        handler = proxy.Handler.__new__(proxy.Handler)
        handler.cfg = self.cfg  # worker disabled, anthropic_direct absent
        decision = {"route": "subscription", "provider": "anthropic", "model": "claude-a", "reason": "jev",
                    "workload": "general", "alternatives": [
                        {"provider": "anthropic", "model": "claude-a"},
                        {"provider": "opencode-console", "model": "opencode-go/oc-a"}]}
        from types import SimpleNamespace as N
        ok = N(choices=[N(message=N(content="done", tool_calls=None), finish_reason="stop")],
               usage=N(prompt_tokens=1, completion_tokens=1, total_tokens=2))
        calls = []
        with patch.object(proxy, "subscription_completion", side_effect=lambda p, m, b: calls.append(p) or ok), \
             patch.object(proxy, "record_event") as record:
            payload = handler.run_subscription({"messages": [{"role": "user", "content": "hi"}]}, decision, "sid")
        self.assertEqual(payload["choices"][0]["message"]["content"], "done")
        self.assertEqual(calls, ["opencode-console"])
        self.assertIn("Anthropic direct is off", record.call_args_list[0].kwargs["error_detail"])

    def test_claude_code_usage_counts_toward_the_claude_share(self):
        import time as _t
        now = _t.time()
        heavy_claude = [(now - 60, "claude-code", "claude-a", 200000, 20000)] * 5
        body = {"messages": [{"role": "user", "content": "refactor this module"}]}
        with self._patches(heavy_claude, picked=None):
            decision = proxy.choose_route(body, {}, {}, self._worker_cfg(), "key", sid="s7")
        self.assertIn("anthropic=", decision["pool_shares"])
        self.assertNotIn("anthropic=0%", decision["pool_shares"])


class ErrorDetailTests(unittest.TestCase):
    def test_detail_is_scrubbed_and_names_the_failover(self):
        class Boom(Exception):
            status_code = 502

            def __str__(self):
                return "upstream said no; Authorization: Bearer abc.def.ghi sk-live-1234567890abcdef"
        text = proxy.error_detail(Boom(), failover_to="opencode-go/kimi")
        self.assertTrue(text.startswith("Boom (HTTP 502): upstream said no"))
        self.assertNotIn("abc.def.ghi", text)
        self.assertNotIn("sk-live", text)
        self.assertTrue(text.endswith("-> failed over to opencode-go/kimi"))

    def test_worker_detail_attribute_wins_over_the_text_free_message(self):
        from routewise import claude_worker
        exc = claude_worker.ClaudeWorkerError("claude worker failed (status 502)", 502,
                                              detail="claude worker failed (status 502, exit 1); subtype=error_max_turns")
        self.assertIn("error_max_turns", proxy.error_detail(exc))

    def test_public_reads_hide_details_until_signed_in(self):
        data = {"events": [{"status": "error", "error_detail": "stderr: /home/x"}]}
        with patch.object(proxy.management, "authorized", return_value=False):
            out = proxy.redact_details(object(), data, "events")
        self.assertEqual(out["events"][0]["error_detail"], "")
        self.assertFalse(out["details_visible"])
        data = {"events": [{"status": "error", "error_detail": "stderr: /home/x"}]}
        with patch.object(proxy.management, "authorized", return_value=True):
            out = proxy.redact_details(object(), data, "events")
        self.assertEqual(out["events"][0]["error_detail"], "stderr: /home/x")


class OpenCodeTransportTests(unittest.TestCase):
    def test_both_opencode_transports_get_a_session_header(self):
        for provider in ("opencode-console", "opencode-go"):
            headers = proxy._opencode_extra_headers(provider, "same prompt")
            self.assertEqual(list(headers), ["x-opencode-session"])
            self.assertEqual(headers, proxy._opencode_extra_headers(provider, "same prompt"))
        self.assertIsNone(proxy._opencode_extra_headers("anthropic", "x"))

    @unittest.skipUnless(HERMES_AGENT, "Hermes's agent package is not on sys.path")
    def test_real_limits_reads_every_pool_provider_and_drops_model_scoped_windows(self):
        import datetime as dt
        from types import SimpleNamespace as N
        reset = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)
        reset_at = reset.timestamp()
        snaps = {
            "openai-codex": N(available=True, windows=[N(label="Roll", used_percent=30,
                                                         reset_at=reset, scope="account")]),
        }
        claude_windows = {"windows": [
            {"label": "Current session", "used_percent": 40, "reset_at": reset_at, "scope": "account"},
            {"label": "Opus week", "used_percent": 99, "reset_at": reset_at, "scope": "model"},
        ], "extra_usage": {"used_percent": 10}}
        go_windows = {"windows": [{"label": "Go rolling (5h)", "used_percent": 5,
                                   "reset_at": None, "scope": "account"}]}
        import agent.account_usage as au
        proxy._LIMIT_CACHE.update(ts=0.0, data={})
        with patch.object(au, "fetch_account_usage", side_effect=lambda p, read_only=True: snaps.get(p)), \
             patch.object(claude_usage, "fetch_oauth_usage", return_value=claude_windows), \
             patch.object(go_subscription, "fetch_usage_windows", return_value=go_windows):
            data = proxy.real_limits(ttl=0, providers=("openai-codex", "anthropic", "opencode-console"))
        self.assertEqual([w["label"] for w in data["anthropic"]], ["Current session", "Extra usage"])
        self.assertEqual(data["openai-codex"][0]["used_percent"], 30)
        self.assertEqual(data["opencode-console"][0]["used_percent"], 5)
        self.assertEqual(data["opencode-console"][0]["label"], "Go rolling (5h)")

    @unittest.skipUnless(HERMES_AGENT, "Hermes's agent package is not on sys.path")
    def test_limit_cache_is_per_provider_set(self):
        import agent.account_usage as au
        proxy._LIMIT_CACHE.update(ts=0.0, data={}, key=None)
        calls = []
        with patch.object(au, "fetch_account_usage", side_effect=lambda p, read_only=True: calls.append(p)):
            proxy.real_limits(providers=("openai-codex",))       # empty cache -> fetch
            proxy.real_limits(providers=("openai-codex",))       # same set -> cached, no fetch
            proxy.real_limits(providers=("openai-codex", "anthropic"))  # different set -> refetch
        self.assertEqual(calls, ["openai-codex", "openai-codex", "openai-codex"])


if __name__ == "__main__":
    unittest.main()
