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
    from routewise.codex_subscription import complete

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

        def wait_turn(self):
            return {'completed': self.wait_for('turn/completed'), 'tool_calls': [], 'agent_text': ''}

        def close(self):
            pass

    MockServer.calls.clear()
    mock_cls = Mock(spec=MockServer)
    mock_cls.side_effect = MockServer

    import routewise.codex_subscription as codex
    with patch.object(codex, '_Server', mock_cls), patch('routewise.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        result = complete(
            {'messages': [{'role': 'user', 'content': 'Hi'}]},
            'gpt-5.4-mini'
        )

    assert len(MockServer.calls) == 1
    inst = MockServer.calls[0]
    assert inst.requests[:2] == [
        ('initialize', {
            'clientInfo': {'name': 'routewise', 'version': '0.3.0'},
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
    from routewise.codex_subscription import _tools_from_body
    assert _tools_from_body({'messages': []}) == []
    assert _tools_from_body({'tools': None}) == []
    assert _tools_from_body({'tools': [{'function': {'name': 'search', 'description': '', 'parameters': {}}}]}) == [
        {'type': 'function', 'name': 'search', 'description': '',
         'inputSchema': {'type': 'object', 'properties': {}}}
    ]


def test_dynamic_tools_match_app_server_schema():
    """codex app-server rejects thread/start without `inputSchema`
    (RPC -32600 "missing field `inputSchema`")."""
    from routewise.codex_subscription import _tools_from_body
    params = {'type': 'object', 'properties': {'q': {'type': 'string'}}, 'required': ['q']}
    [spec] = _tools_from_body({'tools': [{'type': 'function', 'function': {
        'name': 'search', 'description': 'Search', 'parameters': params}}]})
    assert spec == {'type': 'function', 'name': 'search', 'description': 'Search', 'inputSchema': params}
    assert 'parameters' not in spec and 'toolType' not in spec


def test_tool_call_server_request_becomes_openai_tool_calls():
    """Newer app-servers send dynamic tool calls as an `item/tool/call`
    request and block; the adapter must return them as tool_calls."""
    import routewise.codex_subscription as codex

    srv = codex._Server.__new__(codex._Server)
    srv._event_queue = codex.queue.Queue()
    srv.usage = {}
    for ev in (
        {'method': 'thread/tokenUsage/updated', 'params': {'tokenUsage': {'last': {'inputTokens': 9, 'outputTokens': 3}}}},
        {'method': 'item/completed', 'params': {'item': {'type': 'agentMessage', 'text': 'Checking.'}}},
        {'id': 5, 'method': 'item/tool/call', 'params': {'callId': 'call_a', 'tool': 'get_weather',
                                                        'arguments': {'city': 'Istanbul'}, 'threadId': 't', 'turnId': 'u'}},
        {'id': 6, 'method': 'item/tool/call', 'params': {'callId': 'call_b', 'tool': 'get_weather',
                                                        'arguments': {'city': 'Ankara'}, 'threadId': 't', 'turnId': 'u'}},
    ):
        srv._event_queue.put(ev)
    out = srv.wait_turn(timeout=1, drain=0.05)
    assert out['completed'] is None
    assert [c['callId'] for c in out['tool_calls']] == ['call_a', 'call_b']
    assert out['agent_text'] == 'Checking.'
    assert srv.usage == {'inputTokens': 9, 'outputTokens': 3}

    class MockServer:
        usage = {'inputTokens': 9, 'outputTokens': 3}
        def request(self, m, p):
            return {'initialize': {}, 'account/read': {'account': {'type': 'chatgpt'}},
                    'thread/start': {'thread': {'id': 't'}, 'model': 'gpt-x'},
                    'turn/start': {'turn': {'id': 'u'}}}[m]
        def wait_turn(self): return out
        def close(self): pass

    with patch.object(codex, '_Server', Mock(return_value=MockServer())), patch('routewise.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        result = codex.complete({'messages': [{'role': 'user', 'content': 'weather?'}],
                                 'tools': [{'function': {'name': 'get_weather', 'parameters': {}}}]}, 'gpt-x')
    choice = result['choices'][0]
    assert choice['finish_reason'] == 'tool_calls'
    assert choice['message']['content'] == 'Checking.'
    calls = choice['message']['tool_calls']
    assert [c['id'] for c in calls] == ['call_a', 'call_b']
    assert json.loads(calls[1]['function']['arguments']) == {'city': 'Ankara'}
    assert result['usage']['total_tokens'] == 12


def test_system_messages_extraction():
    from routewise.codex_subscription import _system_messages_from_body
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
    import routewise.codex_subscription as codex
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
        def wait_turn(self):
            return {'completed': self.queue.pop(0)['params'], 'tool_calls': [], 'agent_text': ''}
        def close(self): pass

    with patch.object(codex, '_Server', Mock(return_value=MockServer())), patch('routewise.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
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
    import routewise.codex_subscription as codex

    class MockServer:
        def request(self, method, params):
            if method == 'account/read':
                return {'account': {'type': 'personal_access_token'}}
            return {}
        def wait_for(self, method): raise TimeoutError
        def close(self): pass

    with patch.object(codex, '_Server', Mock(return_value=MockServer())), patch('routewise.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        with pytest.raises(RuntimeError, match='subscription'):
            codex.complete({'messages': []}, 'test')


def test_fails_without_user_message():
    import routewise.codex_subscription as codex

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

    with patch.object(codex, '_Server', Mock(return_value=MockServer())), patch('routewise.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        with pytest.raises(ValueError, match='No user message'):
            codex.complete({'messages': []}, 'gpt-5.4-mini')


def _bare_server(codex):
    srv = codex._Server.__new__(codex._Server)
    srv._event_queue = codex.queue.Queue()
    srv.usage = {}
    return srv


def test_wait_turn_idle_timeout_is_reset_by_each_event():
    """A long turn that keeps streaming events must not time out, and the
    idle timeout error must say what was seen and whether codex is alive."""
    import threading, time
    import routewise.codex_subscription as codex

    srv = _bare_server(codex)
    srv._stderr_tail = codex.deque(['boom: upstream stalled'], maxlen=20)
    proc = Mock(); proc.poll.return_value = None
    srv._proc = proc

    def feed():
        for _ in range(4):
            time.sleep(0.1)
            srv._event_queue.put({'method': 'item/agentMessage/delta', 'params': {}})
    t = threading.Thread(target=feed); t.start()
    with pytest.raises(TimeoutError) as exc:
        srv.wait_turn(timeout=0.3, deadline=5)
    t.join()
    msg = str(exc.value)
    assert 'no event for' in msg
    assert '4 events' in msg and 'last=item/agentMessage/delta' in msg
    assert 'codex alive' in msg and 'boom: upstream stalled' in msg


def test_wait_turn_deadline_caps_a_never_ending_turn():
    import threading, time
    import routewise.codex_subscription as codex

    srv = _bare_server(codex)
    stop = threading.Event()

    def feed():
        while not stop.is_set():
            srv._event_queue.put({'method': 'item/agentMessage/delta', 'params': {}})
            time.sleep(0.05)
    t = threading.Thread(target=feed); t.start()
    try:
        start = time.monotonic()
        with pytest.raises(TimeoutError, match='turn deadline'):
            srv.wait_turn(timeout=1, deadline=0.4)
        assert time.monotonic() - start < 1.0
    finally:
        stop.set(); t.join()


def test_wait_turn_reports_exited_codex_process():
    import routewise.codex_subscription as codex

    srv = _bare_server(codex)
    proc = Mock(); proc.poll.return_value = 1
    srv._proc = proc
    with pytest.raises(TimeoutError, match='exited rc=1'):
        srv.wait_turn(timeout=0.1, deadline=5)
