"""Free means zero billed price, never a low relative quota score."""
from unittest.mock import patch
import pytest
from routewise import catalog, proxy, pool


def model(name, price='0', **kw) -> dict:
    return dict(id=name, name=name, pricing={'prompt': price, 'completion': price},
                architecture={'output_modalities': ['text']}, supported_parameters=['tools'],
                context_length=131072, **kw)


def test_free_selection_excludes_paid_audio_and_routers():
    rows = [model('paid', '0.000001'), model('free'), model('openrouter/free')]
    audio = model('audio'); audio['architecture']['output_modalities'] = ['audio']; rows.append(audio)
    with patch.object(catalog, 'cached', return_value={'data': rows}):
        assert [m['id'] for m in catalog.free_models('key')] == ['free']


def test_zero_quota_cost_does_not_bypass_subscription_limit():
    rows = [dict(provider='openai-codex', model='cheap', quota_cost=0.1, quality={'general': 1})]
    assert pool.rank('general', 'simple', rows, {}, limits={
        'openai-codex': [{'used_percent': 100, 'label': 'weekly'}]}) == []


def test_free_fallback_selected_by_jev_not_paid_budget():
    rows = [model('free-a'), model('free-b')]
    cfg = {'routes': {'budget': {'provider': 'openrouter', 'model': 'paid-deepseek'}}}
    with patch.object(catalog, 'free_models', return_value=rows), \
         patch.object(proxy.router, 'select_candidate', return_value=('free-b', 'jev_model')):
        decision = proxy.free_fallback({'messages': [{'role': 'user', 'content': 'hello'}]}, {}, cfg, 'key')
    assert decision['model'] == 'free-b'
    assert decision['free_only'] is True
    assert decision['free_remaining'] == ['free-a']


def test_no_free_candidates_fails_closed():
    with patch.object(catalog, 'free_models', return_value=[]):
        with pytest.raises(RuntimeError, match='free'):
            proxy.free_fallback({'messages': []}, {}, {}, 'key')


def test_exhausted_adapters_execute_free_not_configured_paid_budget():
    handler = proxy.Handler.__new__(proxy.Handler)
    handler.cfg = {'fallback_free_only': True, 'routes': {
        'subscription': [{'provider': 'openai-codex', 'model': 'bad'}],
        'budget': {'provider': 'openrouter', 'model': 'paid'}}}
    handler.key = 'key'
    decision = {'route': 'subscription', 'provider': 'openai-codex', 'model': 'bad'}
    with patch.object(proxy, 'codex_completion', side_effect=RuntimeError('unsupported')), \
         patch.object(proxy, 'record_event'), \
         patch.object(catalog, 'free_models', return_value=[model('free')]), \
         patch.object(catalog, 'benchmark_scores', return_value=({}, '')), \
         patch.object(proxy.router, 'select_candidate', return_value=('free', 'jev_model')), \
         patch.object(proxy.Handler, 'openrouter') as send:
        handler.run_subscription({'messages': []}, decision, 'test')
    assert send.call_args.args[1]['model'] == 'free'
    assert send.call_args.args[1]['free_only'] is True


def test_free_dispatch_revalidates_price_before_inference():
    handler = proxy.Handler.__new__(proxy.Handler)
    handler.cfg = {'fallback_free_only': True}; handler.key = 'key'
    decision = {'route': 'budget', 'provider': 'openrouter', 'model': 'now-paid',
                'free_only': True, 'free_remaining': []}
    with patch.object(catalog, 'free_models', return_value=[]), \
         patch.object(proxy, 'record_event'), \
         patch.object(proxy.urllib.request, 'urlopen') as request, \
         patch.object(proxy.Handler, 'send_json') as send:
        handler.openrouter({'messages': []}, decision, 'test')
    request.assert_not_called()
    assert send.call_args.args[0] >= 400


def test_free_failure_tries_another_free_model_only():
    import io, json, urllib.error
    handler = proxy.Handler.__new__(proxy.Handler)
    handler.cfg = {'fallback_free_only': True}; handler.key = 'key'
    decision = {'route': 'budget', 'provider': 'openrouter', 'model': 'free-a',
                'free_only': True, 'free_remaining': ['free-b']}
    response = io.BytesIO(json.dumps({'choices': [], 'usage': {'cost': 0}}).encode())
    with patch.object(catalog, 'free_models', return_value=[model('free-a'), model('free-b')]), \
         patch.object(proxy, 'record_event'), \
         patch.object(proxy.urllib.request, 'urlopen', side_effect=[
             urllib.error.HTTPError('https://test', 429, 'limited', {}, None), response]) as request, \
         patch.object(proxy.Handler, 'send_json') as send:
        handler.openrouter({'messages': []}, decision, 'test')
    assert request.call_count == 2
    outbound = [json.loads(c.args[0].data) for c in request.call_args_list]
    assert [r['model'] for r in outbound] == ['free-a', 'free-b']
    assert all(r['provider']['max_price']['prompt'] == 0 for r in outbound)
    assert send.call_args.args[0] == 200


def test_error_helpers_accept_bodyless_http_error():
    import urllib.error
    exc = urllib.error.HTTPError('https://test', 429, 'limited', {}, None)
    assert proxy.error_class(exc) == 'quota'
    assert 'HTTP 429' in proxy.error_detail(exc)
    assert pool.backoff_from_error(exc) == 900
