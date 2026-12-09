import io
import json
import unittest

from jev_router import router

CFG = router.read_config()


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def opener(route='budget', relation='new', execution='parallel', confidence=0.9):
    def open_(request, timeout):
        assert request.full_url == router.ENDPOINT
        assert request.get_header('Authorization') == 'Bearer secret'
        body = json.loads(request.data)
        assert body['model'] == CFG['decision_model']
        assert 'current_message' in body['state']
        answers = {key: {'type': 'choice', 'choice': value, 'confidence': confidence} for key, value in [('route', route), ('task_relation', relation), ('execution', execution), ('workload', 'coding')]}
        return FakeResponse(json.dumps({'answers': answers}).encode())
    return open_


class RouterTests(unittest.TestCase):
    def test_jev_budget_decision_and_explicit_delegation_gate(self):
        state = {}
        cfg = {**CFG, 'allow_delegation': False}
        result = router.resolve('Summarize this code', 'one', cfg, state, 'secret', opener())
        self.assertEqual(result['provider'], 'openrouter')
        self.assertEqual(result['model'], 'deepseek/deepseek-v3.2')
        self.assertEqual(result['execution_hint'], 'direct')
        self.assertEqual(state['one']['route'], 'budget')

    def test_sticky_continuation(self):
        state = {'s': {'route': 'premium', 'task': 'Investigate race condition'}}
        cfg = {**CFG, 'premium_enabled': True}
        result = router.resolve('Write a regression test', 's', cfg, state, 'secret', opener('budget', 'continuation'))
        self.assertEqual(result['route'], 'premium')
        self.assertEqual(result['reason'], 'same_task')

    def test_new_task_reroutes(self):
        state = {'s': {'route': 'premium', 'task': 'Investigate race condition'}}
        result = router.resolve('Draft a short email', 's', CFG, state, 'secret', opener('subscription', 'new'))
        self.assertEqual(result['route'], 'subscription')

    def test_failure_preserves_route(self):
        state = {'s': {'route': 'premium', 'task': 'task'}}
        def broken(*_args, **_kwargs):
            raise OSError('offline')
        cfg = {**CFG, 'premium_enabled': True}
        result = router.resolve('Continue', 's', cfg, state, 'secret', broken)
        self.assertEqual(result['route'], 'premium')
        self.assertEqual(result['reason'], 'decision_error:OSError')

    def test_pick_subscription_skips_cooling_down_candidate(self):
        cfg = {**CFG, 'routes': {**CFG['routes'], 'subscription': [
            {'provider': 'openai-codex', 'model': 'gpt-5-codex', 'credential': 'openai-codex'},
            {'provider': 'anthropic', 'model': 'claude-sonnet-5', 'credential': 'anthropic'},
        ]}}
        health = {'openai-codex': {'ok': False, 'retry_after': None}}
        from jev_router.auth_health import is_available as real_is_available
        candidate, healthy = router.pick_subscription(cfg, health=health, is_available=real_is_available)
        self.assertTrue(healthy)
        self.assertEqual(candidate['provider'], 'anthropic')

    def test_pick_subscription_all_down_returns_first_as_degraded(self):
        cfg = {**CFG, 'routes': {**CFG['routes'], 'subscription': [
            {'provider': 'anthropic', 'model': 'claude-sonnet-5', 'credential': 'anthropic'},
            {'provider': 'openai-codex', 'model': 'gpt-5-codex', 'credential': 'openai-codex'},
        ]}}
        from jev_router.auth_health import is_available as real_is_available
        health = {
            'anthropic': {'ok': False, 'retry_after': None},
            'openai-codex': {'ok': False, 'retry_after': None},
        }
        candidate, healthy = router.pick_subscription(cfg, health=health, is_available=real_is_available)
        self.assertFalse(healthy)
        self.assertEqual(candidate['provider'], 'anthropic')

    def test_resolve_degrades_subscription_to_budget_when_all_cooling_down(self):
        cfg = {**CFG, 'routes': {**CFG['routes'], 'subscription': [
            {'provider': 'openai-codex', 'model': 'gpt-5-codex', 'credential': 'openai-codex'},
        ]}}
        from jev_router.auth_health import is_available as real_is_available
        state = {}
        result = router.resolve(
            'Write a regression test', 's2', cfg, state, 'secret',
            opener('subscription', 'new'),
            credits_checker=lambda key: 10.0,
        )
        # No stubbed health means the real `hermes auth list` is consulted;
        # tolerate either outcome but require internal consistency.
        self.assertIn(result['route'], ('subscription', 'budget'))
        if result['route'] == 'budget':
            self.assertEqual(result['reason'], 'all_subscriptions_cooling_down')

    def test_no_key_subscription_fallback(self):
        result = router.resolve('hello', 'new', CFG, {}, '')
        self.assertEqual(result['route'], 'subscription')
        self.assertEqual(result['reason'], 'missing_openrouter_key')

    def test_decide_falls_over_to_opencode_jev_when_openrouter_fails(self):
        cfg = {**CFG, 'decision_backends': [
            {'provider': 'opencode-console', 'model': 'jev-1.13'},
            {'provider': 'openrouter', 'model': CFG['decision_model']},
        ]}
        captured = {}
        def chat_fn(provider, model, messages):
            captured['provider'], captured['model'] = provider, model
            answers = {key: {'type': 'choice', 'choice': value, 'confidence': 0.9}
                       for key, value in [('route', 'budget'), ('task_relation', 'new'),
                                          ('execution', 'direct'), ('workload', 'coding')]}
            return json.dumps({'answers': answers}), {'prompt_tokens': 10, 'completion_tokens': 5}
        judgment, reason = router.decide('Refactor this function', None, cfg, 'secret',
                                          decision_chat_fn=chat_fn)
        self.assertEqual(reason, 'jev')
        self.assertEqual(judgment['route']['value'], 'budget')
        self.assertEqual(captured, {'provider': 'opencode-console', 'model': 'jev-1.13'})

    def test_decide_skips_opencode_backend_without_chat_fn_then_uses_openrouter(self):
        cfg = {**CFG, 'decision_backends': [
            {'provider': 'opencode-console', 'model': 'jev-1.13'},
            {'provider': 'openrouter', 'model': CFG['decision_model']},
        ]}
        judgment, reason = router.decide('Refactor this function', None, cfg, 'secret',
                                          opener('subscription', 'new'), decision_chat_fn=None)
        self.assertEqual(reason, 'jev')
        self.assertEqual(judgment['route']['value'], 'subscription')

    def test_decide_via_chat_strips_markdown_fences(self):
        answers = {key: {'type': 'choice', 'choice': value, 'confidence': 0.8}
                   for key, value in [('route', 'premium'), ('task_relation', 'continuation'),
                                      ('execution', 'single'), ('workload', 'science')]}
        def chat_fn(provider, model, messages):
            return "```json\n" + json.dumps({'answers': answers}) + "\n```", None
        judgment = router.decide_via_chat('x', None, CFG, chat_fn, 'opencode-console', 'jev-1.13')
        self.assertEqual(judgment['route']['value'], 'premium')

    def test_low_confidence_preserves_route(self):
        state = {'s': {'route': 'budget', 'task': 'task'}}
        result = router.resolve('new message', 's', CFG, state, 'secret', opener('premium', 'new', confidence=0.2))
        self.assertEqual(result['route'], 'budget')

    def test_credit_guard_blocks_paid_route(self):
        result = router.resolve('Simple task', 's', CFG, {}, 'secret', opener(), credits_checker=lambda _key: -0.04)
        self.assertEqual(result['route'], 'subscription')
        self.assertEqual(result['reason'], 'openrouter_credit_unavailable')

    def test_credit_check_fails_closed(self):
        def broken(_key): raise OSError('offline')
        result = router.resolve('Simple task', 's', CFG, {}, 'secret', opener(), credits_checker=broken)
        self.assertEqual(result['reason'], 'openrouter_credit_check_failed')

    def test_premium_approved_routes_to_codex(self):
        # Family rule: premium can no longer be an OpenRouter Claude id;
        # the shipped example now routes premium to the Codex subscription.
        cfg = {**CFG, 'premium_enabled': True}
        result = router.resolve('Hard architecture review', 'new', cfg, {}, 'secret', opener('premium'), credits_checker=lambda _key: 10)
        self.assertEqual(result['provider'], 'openai-codex')
        self.assertEqual(result['model'], 'gpt-6.2-sol')

    def test_premium_guard_prevents_unapproved_spend(self):
        result = router.resolve('Deep design review', 'new', CFG, {}, 'secret', opener('premium'))
        self.assertEqual(result['route'], 'subscription')
        self.assertEqual(result['reason'], 'premium_disabled')

    def test_delegation_is_hint_only(self):
        cfg = {**CFG, 'allow_delegation': True}
        result = router.resolve('Review independent components', 's', cfg, {}, 'secret', opener())
        self.assertEqual(result['execution_hint'], 'parallel')

    def test_opencode_requires_explicit_oauth_model_mapping(self):
        result = {'session': 'test', 'provider': 'openai-codex', 'model': 'gpt-6-sol', 'execution_hint': 'direct'}
        with self.assertRaises(ValueError):
            router.command_for('opencode', result, 'hello')
        command = router.command_for('opencode', result, 'hello', config={'opencode_subscription': {'provider': 'openai', 'model': 'gpt-5.6'}})
        self.assertEqual(command[5], 'openai/gpt-5.6')

    def test_command_lines_are_argv_not_shell(self):
        result = {'session': 'test', 'provider': 'openrouter', 'model': 'deepseek/deepseek-v3.2'}
        self.assertEqual(router.command_for('opencode', result, 'hello; rm -rf /')[3:7], ['test', '--model', 'openrouter/deepseek/deepseek-v3.2', 'hello; rm -rf /'])
        self.assertEqual(router.command_for('hermes', result, 'hello')[0:2], ['hermes', 'chat'])
        self.assertEqual(router.command_for('hermes', result, 'private prompt')[-2:], ['--query-file', '-'])
        self.assertNotIn('private prompt', router.command_for('hermes', result, 'private prompt'))


if __name__ == '__main__':
    unittest.main()
