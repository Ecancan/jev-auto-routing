"""Contract tests: the native Codex process owns all subscription secrets."""
import pytest
import json
from unittest.mock import Mock, patch, sentinel, call


# -----------------------------------------------------------------------------

def test_complete_uses_native_subscription_and_returns_chat_completion():
    """
    The adapter must start an ephemeral thread, preserve dynamic tools,
    and produce an OpenAI‑compatible dict.
    """
    from jev_router.codex_subscription import complete

    class MockServer:
        calls = []
        def __init__(self):
            self.requests = []
            self.responses = {
                'initialize': {},
                'account/read': {'account': {'type': 'chatgpt'}},
                'thread/start': {'thread': {'id': 'thread_1'}, 'model': 'gpt-5.4-mini', 'modelProvider': 'openai'},
                'turn/start': {'turn': {'id': 'turn_1'}},
            }
            self.notifications = [
                {'method': 'turn/completed', 'params': {'turn': {
                    'id': 'turn_1',
                    'status': 'completed',
                    'items': [
                        {'type': 'agentMessage', 'text': 'Hello world'}
                    ],
                    'tokenUsage': {'inputTokens': 15, 'outputTokens': 8}
                }}}
            ]
            self.queue = list(self.notifications)
            MockServer.calls.append(self)

        def request(self, method, params):
            self.requests.append((method, params))
            result = self.responses.get(method)
            if result is None:
                raise ValueError(f'Unmocked request: {method}')
            return result

        def wait_for(self, method):
            if not self.queue:
                raise TimeoutError
            n = self.queue.pop(0)
            if n['method'] != method:
                raise ValueError(f'Expected {method} got {n["method"]}')
            return n['params']

        def close(self):
            pass

    MockServer.calls.clear()
    mock_cls = Mock(spec=MockServer)
    mock_cls.side_effect = MockServer

    import jev_router.codex_subscription as codex
    with patch.object(codex, '_Server', mock_cls), patch('jev_router.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        result = complete(
            {'messages': [{'role': 'user', 'content': 'Hi'}]},
            'gpt-5.4-mini'
        )

    assert len(MockServer.calls) == 1
    inst = MockServer.calls[0]
    assert inst.requests[:2] == [
        ('initialize', {
            'clientInfo': {'name': 'jev_router', 'version': '0.3.0'},
            'capabilities': {'experimentalApi': True}
        }),
        ('account/read', {'refreshToken': True})
    ]
    assert inst.requests[2][0] == 'thread/start'
    assert inst.requests[2][1]['model'] == 'gpt-5.4-mini'
    assert inst.requests[3][0] == 'turn/start'
    assert inst.requests[3][1]['input'][0]['text'] == 'Hi'
    assert result['object'] == 'chat.completion'
    assert result['model'] == 'gpt-5.4-mini'
    assert result['choices'] == [{
        'index': 0,
        'message': {'role': 'assistant', 'content': 'Hello world'},
        'finish_reason': 'stop'
    }]
    assert result['usage'] == {
        'prompt_tokens': 15,
        'completion_tokens': 8,
        'total_tokens': 23
    }


def test_complete_without_dynamic_tools():
    from jev_router.codex_subscription import _tools_from_body
    assert _tools_from_body({'messages': []}) == []
    assert _tools_from_body({'tools': None}) == []
    assert _tools_from_body({'tools': [{'function': {'name': 'search', 'description': '', 'parameters': {}}}]}) == [
        {'name': 'search', 'description': '', 'parameters': {}, 'toolType': 'FunctionTool'}
    ]


def test_system_messages_extraction():
    from jev_router.codex_subscription import _system_messages_from_body
    assert _system_messages_from_body({'messages': []}) == ''
    body = {'messages': [
        {'role': 'system', 'content': 'You are a helpful assistant.'},
        {'role': 'user', 'content': 'Hello'},
        {'role': 'system', 'content': 'Second system message.'}
    ]}
    assert _system_messages_from_body(body) == 'You are a helpful assistant.\n\nSecond system message.'


def test_works_with_tool_calls():
    """
    A turn that contains toolCall items (Codex dynamic tools) is translated correctly.
    """
    import jev_router.codex_subscription as codex
    import json

    body = {
        'messages': [{'role': 'user', 'content': 'Search for x'}],
        'tools': [
            {'function': {
                'name': 'web_search',
                'description': '',
                'parameters': {}
            }}
        ],
        'tool_choice': 'any'
    }

    class MockServer:
        def __init__(self):
            self.responses = {
                'initialize': {},
                'account/read': {'account': {'type': 'chatgpt'}},
                'thread/start': {'thread': {'id': 't1'}, 'model': 'gpt-5.4-mini', 'modelProvider': 'openai'},
                'turn/start': {'turn': {'id': 'turn1'}},
            }
            self.queue = [{'method': 'turn/completed', 'params': {'turn': {
                'id': 'turn1',
                'status': 'completed',
                'items': [
                    {'type': 'toolCall', 'toolCallType': 'function',
                     'callId': 'call_123',
                     'function': {'name': 'web_search', 'arguments': {'query': 'x'}}}
                ],
                'tokenUsage': {'inputTokens': 200, 'outputTokens': 0}
            }}}]
        def request(self, m, p): return self.responses[m]
        def wait_for(self, m): return self.queue.pop(0)['params']
        def close(self): pass

    with patch.object(codex, '_Server', Mock(return_value=MockServer())), patch('jev_router.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        result = codex.complete(body, 'gpt-5.4-mini')
    # The adapter should still return a choice (no assistant text, but tool_calls).
    choice = result['choices'][0]
    assert choice['message']['role'] == 'assistant'
    assert 'content' not in choice['message']
    assert len(choice['message']['tool_calls']) == 1
    tc = choice['message']['tool_calls'][0]
    assert tc['function']['name'] == 'web_search'
    assert json.loads(tc['function']['arguments']) == {'query': 'x'}


def test_raises_on_unsupported_account_type():
    import jev_router.codex_subscription as codex

    class MockServer:
        def request(self, method, params):
            if method == 'account/read':
                return {'account': {'type': 'personal_access_token'}}
            return {}
        def wait_for(self, method): raise TimeoutError
        def close(self): pass

    with patch.object(codex, '_Server', Mock(return_value=MockServer())), patch('jev_router.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        with pytest.raises(RuntimeError, match='subscription'):
            codex.complete({'messages': []}, 'test')


def test_fails_without_user_message():
    import jev_router.codex_subscription as codex

    class MockServer:
        def request(self, m, p):
            if m == 'account/read':
                return {'account': {'type': 'chatgpt'}}
            if m == 'initialize':
                return {}
            if m == 'thread/start':
                return {'thread': {'id': 't1'}, 'model': 'gpt-5.4-mini', 'modelProvider': 'openai'}
            return {}
        def wait_for(self, m): raise TimeoutError
        def close(self): pass

    with patch.object(codex, '_Server', Mock(return_value=MockServer())), patch('jev_router.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        with pytest.raises(ValueError, match='No user message'):
            codex.complete({'messages': []}, 'gpt-5.4-mini')
