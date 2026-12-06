import io
import urllib.error
import pytest
from jev_router import go_subscription as go

@pytest.mark.parametrize('bad', [{}, {'status': 'limited', 'percent': 0}, {'status': 'ok', 'percent': 100}, {'status': 'ok', 'percent': True}, {'status': 'ok', 'percent': float('nan')}])
def test_invalid_allowance_never_reaches_inference(monkeypatch, bad):
    monkeypatch.setattr(go, 'read_go_key', lambda: 'fixture')
    calls = []
    def request(url, key, body=None):
        calls.append(url)
        return {'usage': {name: bad for name in ('rolling', 'weekly', 'monthly')}}
    monkeypatch.setattr(go, '_request', request)
    with pytest.raises(go.GoSubscriptionError, match='allowance'):
        go.complete({'messages': []}, 'paid-model')
    assert calls == [go.USAGE_URL]


def test_upstream_error_body_never_exposes_secrets(monkeypatch):
    class Opener:
        def open(self, *args, **kwargs):
            raise urllib.error.HTTPError(go.USAGE_URL, 403, 'denied', {}, io.BytesIO(b'{"error":{"message":"secret-fixture"}}'))
    monkeypatch.setattr(go.urllib.request, 'build_opener', lambda *args: Opener())
    with pytest.raises(go.GoSubscriptionError) as caught:
        go._request(go.USAGE_URL, 'fixture')
    assert 'secret-fixture' not in str(caught.value)
    assert caught.value.status_code == 403
