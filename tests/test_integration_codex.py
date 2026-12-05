"""Integration test with the proxy's subscription_completion."""
import json
from unittest.mock import Mock, patch
import pytest


def test_proxy_subscription_completion_uses_codex_adapter():
    from jev_router.proxy import subscription_completion

    mock_resp = {
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'test'}}],
        'usage': {'total_tokens': 10},
        'model': 'gpt-5.4-mini'
    }

    with patch('jev_router.codex_subscription.complete', return_value=mock_resp) as mock_complete:
        body = {'messages': [{'role': 'user', 'content': 'hi'}]}
        result = subscription_completion('openai-codex', 'gpt-5.4-mini', body)

    mock_complete.assert_called_once_with({'messages': [{'role': 'user', 'content': 'hi'}], 'stream': False}, 'gpt-5.4-mini')
    assert result is mock_resp


def test_proxy_subscription_completion_fails_on_unknown_provider():
    from jev_router.proxy import subscription_completion
    with pytest.raises(ValueError, match='Unsupported subscription provider'):
        subscription_completion('unknown', 'test', {})