#!/usr/bin/env python3
"""
OpenAI Codex subscription adapter for Routewise.

Uses the installed codex-cli app-server, which automatically loads OAuth tokens
from the Codex config directory. Sends a single turn to the native provider
on an ephemeral thread, preserving dynamic tools and real-time refresh.

The contract:
- Calls `initialize`, `account/read`, `thread/start`, `turn/start`.
- Waits for `turn/completed`.
- Translates agentMessage items into an OpenAI chat completion dict.
- The codex process owns all subscription secrets; no token copying.
"""
import json
import subprocess
import threading
import queue
import logging
import shutil
import time
from collections import deque
from typing import Optional, Any, Dict, List, Union
from collections.abc import Generator

logger = logging.getLogger(__name__)

# wait_turn: max silence between two app-server events, and max turn length.
TURN_IDLE_TIMEOUT = 60.0
TURN_DEADLINE = 300.0


def _ensure_codex_available() -> None:
    if shutil.which('codex') is None:
        raise RuntimeError(
            'Codex CLI not found (install with `pipx install openai-codex`).'
        )


class _Server:
    __slots__ = ('_proc', '_stdin', '_receive_thread', '_event_queue', 'usage',
                 '_stderr_tail', '_stderr_thread')

    def __init__(self) -> None:
        try:
            self._proc = subprocess.Popen(
                ['codex', 'app-server', '--listen', 'stdio://'],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
        except FileNotFoundError as e:
            raise RuntimeError(
                'Codex CLI not found (install with `pipx install openai-codex`).'
            ) from e
        assert self._proc.stdin is not None
        self._stdin = self._proc.stdin
        self._event_queue = queue.Queue()
        self.usage: dict = {}
        self._receive_thread = threading.Thread(
            target=self._receive_loop, daemon=True)
        self._receive_thread.start()
        # stderr must be drained: an unread pipe fills up and blocks codex.
        self._stderr_tail = deque(maxlen=20)
        self._stderr_thread = threading.Thread(
            target=self._stderr_loop, daemon=True)
        self._stderr_thread.start()
        self._send({'method': 'initialized'})

    def _stderr_loop(self):
        for line in self._proc.stderr:
            stripped = line.rstrip()
            if stripped:
                self._stderr_tail.append(stripped[:300])

    def _diagnostics(self) -> str:
        proc = getattr(self, '_proc', None)
        rc = proc.poll() if proc is not None else None
        alive = 'alive' if proc is not None and rc is None else f'exited rc={rc}'
        tail = list(getattr(self, '_stderr_tail', None) or [])[-5:]
        return f"codex {alive}; stderr tail: {' | '.join(tail) or '-'}"

    def _receive_loop(self):
        for line in self._proc.stdout:
            stripped = line.rstrip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
                self._event_queue.put(obj)
            except json.JSONDecodeError:
                logger.debug('Invalid JSON line: %s', stripped[:100])

    def _send(self, obj: dict) -> None:
        line = json.dumps(obj) + '\n'
        try:
            self._stdin.write(line)
            self._stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise RuntimeError(f"Codex stdin broken: {e}")

    def request(self, method: str, params: dict) -> dict:
        """Send a JSON‑RPC request and wait for a response with matching ID."""
        from random import randbytes
        rid = randbytes(8).hex()
        self._send({'id': rid, 'method': method, 'params': params})
        while True:
            try:
                recv = self._event_queue.get(timeout=30.0)
            except queue.Empty:
                raise TimeoutError(f'{method} timed out')
            if recv.get('id') == rid:
                if 'error' in recv:
                    raise RuntimeError(f'RPC error {method}: {recv["error"]}')
                return recv.get('result', {})

    def wait_for(self, method: str) -> dict:
        """Wait for a notification with the given method."""
        while True:
            try:
                recv = self._event_queue.get(timeout=15.0)
            except queue.Empty:
                raise TimeoutError(f'Expected {method} but nothing arrived')
            if recv.get('method') == 'thread/tokenUsage/updated':
                self.usage = recv.get('params', {}).get('tokenUsage', {}).get('last', {})
            if recv.get('method') == method:
                return recv.get('params', {})

    def wait_turn(self, timeout: float = TURN_IDLE_TIMEOUT, drain: float = 0.5,
                  deadline: float = TURN_DEADLINE) -> dict:
        """Run the turn until it completes or the model calls a dynamic tool.

        Newer codex app-servers deliver dynamic tool calls as a server->client
        JSON-RPC *request* (`item/tool/call`) and block until the client
        answers.  Routewise does not execute tools itself: it hands the call
        back to its caller as OpenAI `tool_calls`, so it stops the turn here
        (the thread is ephemeral and the process is closed afterwards).

        `timeout` is the longest silence allowed between two events (it is
        reset by every event); `deadline` caps the whole turn.

        Returns {'completed': params|None, 'tool_calls': [params...],
                 'agent_text': str}.
        """
        out = {'completed': None, 'tool_calls': [], 'agent_text': ''}
        start = time.monotonic()
        events = 0
        last_method = None
        while True:
            elapsed = time.monotonic() - start
            remaining = deadline - elapsed
            wait = drain if out['tool_calls'] else timeout
            try:
                if remaining <= 0:
                    raise queue.Empty
                recv = self._event_queue.get(timeout=min(wait, remaining))
            except queue.Empty:
                if out['tool_calls']:
                    return out
                elapsed = time.monotonic() - start
                why = ('turn deadline %.0fs reached' % deadline
                       if elapsed >= deadline
                       else 'no event for %.0fs' % wait)
                detail = ('%s after %.1fs, %d events, last=%s, agent_text=%d chars; %s'
                          % (why, elapsed, events, last_method,
                             len(out['agent_text']), self._diagnostics()))
                logger.warning('codex wait_turn timeout: %s', detail)
                raise TimeoutError(
                    'Expected turn/completed but nothing arrived (%s)' % detail)
            events += 1
            method = recv.get('method')
            last_method = method or ('response' if 'id' in recv else '?')
            params = recv.get('params', {}) or {}
            if method == 'thread/tokenUsage/updated':
                self.usage = params.get('tokenUsage', {}).get('last', {})
            elif method == 'item/completed':
                item = params.get('item') or {}
                if item.get('type') == 'agentMessage' and item.get('text'):
                    out['agent_text'] = item['text']
            elif method == 'item/tool/call' and 'id' in recv:
                # Parallel calls arrive back to back; collect them briefly.
                out['tool_calls'].append(params)
            elif method == 'turn/completed':
                out['completed'] = params
                return out

    def close(self):
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()


def complete(body: dict, model: str) -> dict:
    """
    Return an OpenAI ChatCompletion dict for the given request.

    body: OpenAI ChatCompletion request as dict, e.g.
          {"messages": [{"role":"user","content":"Hello"}], "stream": False}
    model: the model name to request (must be a valid Codex model).
    """
    _ensure_codex_available()
    server = _Server()
    try:
        # Negotiate capabilities.
        server.request('initialize', {
            'clientInfo': {'name': 'routewise', 'version': '0.3.0'},
            'capabilities': {'experimentalApi': True}
        })
        # Refresh token to ensure live account.
        account = server.request('account/read', {'refreshToken': True})
        acc = account.get('account', {})
        if not acc or acc.get('type') != 'chatgpt':
            raise RuntimeError('Not a ChatGPT subscription account')

        # Start an ephemeral thread with dynamic tools enabled.
        dynamic_tools = _tools_from_body(body)
        base_inst = _system_messages_from_body(body)
        thread = server.request('thread/start', {
            'model': model,
            'modelProvider': 'openai',
            'ephemeral': True,
            'approvalPolicy': 'untrusted',
            'sandbox': 'read-only',
            'config': {
                'features.shell_tool': False,
                'features.apply_patch_freeform': False,
                'web_search': 'disabled',
                'mcp_servers': {}
            },
            'dynamicTools': dynamic_tools,
            'baseInstructions': base_inst,
        })
        thread_id = thread['thread']['id']
        selected_model = thread['model']

        # Start a turn with the user message.
        user_msg = next((m for m in body.get('messages', [])
                         if m.get('role') == 'user'), None)
        if not user_msg:
            raise ValueError('No user message in body')
        content = user_msg.get('content', '')
        if isinstance(content, list):
            text = ' '.join(part.get('text', '') for part in content
                            if isinstance(part, dict))
        else:
            text = str(content)

        turn = server.request('turn/start', {
            'threadId': thread_id,
            'input': [{
                'type': 'text',
                'text': text,
                'text_elements': []
            }],
            'toolChoice': body.get('tool_choice', 'auto'),
            'maxTokens': body.get('max_tokens'),
            'temperature': body.get('temperature'),
            'topP': body.get('top_p'),
        })
        turn_id = turn['turn']['id']

        # Run the turn until it completes or asks for a dynamic tool.
        result = server.wait_turn()
        completed = result['completed']
        if completed is None:
            agent = ({'type': 'agentMessage', 'text': result['agent_text']}
                     if result['agent_text'] else None)
            tool_calls = [_tool_call_from_request(p) for p in result['tool_calls']]
        else:
            if completed.get('turn', {}).get('id') != turn_id:
                raise RuntimeError('Turn ID mismatch')
            if completed['turn'].get('status', 'completed') != 'completed':
                err = (completed['turn'].get('error') or {}).get('message', '')
                raise RuntimeError('Codex turn failed: ' + err[:200])
            items = completed.get('turn', {}).get('items', [])
            agent = _find_agent_message(items)
            # Older app-servers reported tool calls as turn items.
            tool_calls = [item for item in items
                          if item.get('type') == 'toolCall'
                          and item.get('toolCallType') == 'function']

        # Build OpenAI‑like response.
        choices = []
        if not (agent or tool_calls):
            raise RuntimeError('Codex turn produced no assistant output')
        if agent or tool_calls:
            message = {'role': 'assistant'}
            if agent:
                message['content'] = agent.get('text', '')
            if tool_calls:
                message['tool_calls'] = [{
                    'id': item.get('callId', ''),
                    'type': 'function',
                    'function': {
                        'name': item.get('function', {}).get('name'),
                        'arguments': _arguments_json(item.get('function', {}).get('arguments', {}))
                    }
                } for item in tool_calls if item.get('function')]
            choices.append({
                'index': 0,
                'message': message,
                'finish_reason': 'tool_calls' if tool_calls else 'stop'
            })

        usage = (getattr(server, 'usage', None)
                 or (completed or {}).get('turn', {}).get('tokenUsage', {}))
        return {
            'id': f"chatcmpl-{turn_id[:28]}",
            'object': 'chat.completion',
            'created': int(subprocess.run(['date', '+%s'],
                                          capture_output=True, text=True).stdout.strip()),
            'model': selected_model,
            'choices': choices,
            'usage': {
                'prompt_tokens': usage.get('inputTokens', 0),
                'completion_tokens': usage.get('outputTokens', 0),
                'total_tokens': usage.get('inputTokens', 0) + usage.get('outputTokens', 0)
            }
        }
    finally:
        server.close()


def _tools_from_body(body: dict) -> list:
    tools = body.get('tools')
    if not tools:
        return []
    dynamic = []
    for tool in tools:
        func = tool.get('function', {})
        # codex app-server DynamicToolSpec (FunctionDynamicToolSpec):
        # required keys are type, name, description and inputSchema.
        dynamic.append({
            'type': 'function',
            'name': func.get('name'),
            'description': func.get('description') or '',
            'inputSchema': func.get('parameters') or {'type': 'object', 'properties': {}},
        })
    return dynamic


def _system_messages_from_body(body: dict) -> str:
    system = []
    for msg in body.get('messages', []):
        if msg.get('role') == 'system':
            system.append(msg.get('content', ''))
    return '\n\n'.join(system)


def _tool_call_from_request(params: dict) -> dict:
    """`item/tool/call` request params -> the legacy toolCall item shape."""
    return {
        'type': 'toolCall',
        'toolCallType': 'function',
        'callId': params.get('callId', ''),
        'function': {'name': params.get('tool'), 'arguments': params.get('arguments', {})},
    }


def _arguments_json(arguments) -> str:
    if isinstance(arguments, str):
        return arguments
    return json.dumps(arguments if arguments is not None else {})


def _find_agent_message(items: List[dict]) -> Optional[dict]:
    for item in items:
        if item.get('type') == 'agentMessage':
            return item
    return None


def fetch_catalog(fallback):
    """slug -> model info for the signed-in account (``model/list`` over app-server)."""
    _ensure_codex_available()
    server = _Server()
    try:
        server.request('initialize', {
            'clientInfo': {'name': 'routewise', 'version': '0.3.0'},
            'capabilities': {'experimentalApi': True}})
        rows = server.request('model/list', {}).get('data', [])
    finally:
        server.close()
    models = {}
    for row in rows:
        slug = row.get('model') or row.get('id')
        if slug and ':' not in slug and not row.get('hidden'):
            models[slug] = {'description': row.get('description') or row.get('displayName') or ''}
    return models or {fallback: {'description': 'Configured fallback; live catalog unavailable'}}



def fetch_rate_limits():
    """Codex plan windows via the app-server's ``account/rateLimits/read``.

    Read-only; fail-open (None). Credentials stay inside the codex CLI."""
    try:
        _ensure_codex_available()
    except Exception:
        return None
    server = _Server()
    try:
        server.request('initialize', {'clientInfo': {'name': 'routewise', 'version': '0.3.0'},
                                      'capabilities': {'experimentalApi': True}})
        data = server.request('account/rateLimits/read', {})
    except Exception:
        return None
    finally:
        server.close()
    limits = (data or {}).get('rateLimits') or {}
    windows = []
    for key in ('primary', 'secondary'):
        win = limits.get(key)
        if not isinstance(win, dict) or not isinstance(win.get('usedPercent'), (int, float)):
            continue
        mins = win.get('windowDurationMins') or 0
        label = 'Codex 5h' if mins == 300 else 'Codex weekly' if mins == 10080 else 'Codex %dm' % mins
        windows.append({'label': label, 'used_percent': float(win['usedPercent']),
                        'reset_at': win.get('resetsAt')})
    return windows or None
