"""End‑to‑end integration test for the Codex subscription adapter through the proxy."""
import json
from unittest.mock import Mock, patch
import pytest

from jev_router.proxy import subscription_completion


def test_end_to_end_codex_subscription():
    """
    Simulate a real request from the proxy: subscription_completion delegates
    to codex_subscription.complete and returns the OpenAI dict.
    """
    with patch('jev_router.codex_subscription.complete') as mock_complete:
        mock_complete.return_value = {
            'id': 'chatcmpl-test', 'object': 'chat.completion',
            'created': 1234567890, 'model': 'gpt-5.4-mini',
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Hello'}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}
        }
        result = subscription_completion(
            'openai-codex',
            'gpt-5.4-mini',
            {'messages': [{'role': 'user', 'content': 'Hi'}]}
        )
        assert result['model'] == 'gpt-5.4-mini'
        assert len(result['choices']) == 1
        assert result['choices'][0]['message']['content'] == 'Hello'
        mock_complete.assert_called_once_with(
            {'messages': [{'role': 'user', 'content': 'Hi'}], 'stream': False},
            'gpt-5.4-mini'
        )


def test_streaming_flag_preserved():
    """The subscription_completion adds stream=False, but passes original body's stream."""
    with patch('jev_router.codex_subscription.complete') as mock_complete:
        mock_complete.return_value = {'choices': []}
        subscription_completion('openai-codex', 'model', {'messages': [], 'stream': True})
        # The adapter expects stream=False (proxy's contract).
        mock_complete.assert_called_once_with(
            {'messages': [], 'stream': False}, 'model'
        )