import importlib.util
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('build_matrix', Path(__file__).parents[1] / 'scripts/build_matrix.py')
bm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bm)

def model(id='vendor/current:free', **changes):
    row = {'id': id, 'architecture': {'output_modalities': ['text']}, 'pricing': {'prompt': '0', 'completion': '0', 'request': '0'}}
    row.update(changes)
    return row

@pytest.mark.parametrize('row', [model(), model('vendor/temporary-zero')])
def test_accept_actual_zero_price_text_models(row):
    assert bm.is_free_text_model(row)

@pytest.mark.parametrize('row', [model('openrouter/free'), model('openrouter/auto'), model(architecture={'output_modalities': ['image']}), model(pricing={'prompt':'0','completion':'0','request':'0.01'}), model(pricing={'prompt':'0'}), model(pricing={'prompt':'nan','completion':'0'}), model(pricing={'prompt':'0','completion':'-1'})])
def test_reject_non_free_or_non_text_or_router(row):
    assert not bm.is_free_text_model(row)

def test_build_separates_free_from_go_quota(monkeypatch, tmp_path):
    from jev_router import catalog, proxy
    monkeypatch.setattr(proxy, 'openrouter_key', lambda: 'fixture')
    monkeypatch.setattr(bm, 'OUT_JSON', tmp_path / 'matrix.json')
    monkeypatch.setattr(bm, 'OUT_MD', tmp_path / 'matrix.md')
    monkeypatch.setattr(bm.paths, 'ensure_var_dir', lambda: None)
    monkeypatch.setattr(bm, 'pool_subscriptions', lambda: {'opencode-go': {'paid': ['vendor/current:free'], 'expensive': ['vendor/paid']}})
    monkeypatch.setattr(catalog, '_fetch', lambda url, key: {'data': [model(), model('openrouter/free'), model('vendor/paid', pricing={'prompt':'0.01','completion':'0.02'})]} if url.endswith('/models') else {'data': []})
    rows = bm.build(probe_live=False)['models']
    assert {r['model'] for r in rows if r['provider']=='openrouter'} == {'vendor/current:free'}
    assert all(r['free'] is False for r in rows if r['provider']=='opencode-go')
    assert all(r['quota_cost'] != .1 for r in rows if r['provider']=='opencode-go')
    assert next(r for r in rows if r['provider']=='openrouter')['free'] is True


def test_codex_matrix_uses_actual_cli_catalog_not_stale_ids(monkeypatch):
    from jev_router import codex_subscription
    monkeypatch.setattr(codex_subscription, 'fetch_catalog', lambda fallback: {'gpt-6-astra': {}, 'new-live': {}})
    subscriptions = {'openai-codex': {'stale': ['old-score'], 'gpt-6-astra': ['known-score']}}
    bm.refresh_codex_models(subscriptions)
    assert subscriptions['openai-codex'] == {'gpt-6-astra': ['known-score'], 'new-live': []}
