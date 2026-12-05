import queue
#!/usr/bin/env python3
"""
OpenAI Codex subscription adapter for Jev router.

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
from typing import Optional, Any, Dict, List, Union
from collections.abc import Generator

logger = logging.getLogger(__name__)


def _ensure_codex_available() -> None:
    if shutil.which('codex') is None:
        raise RuntimeError(
            'Codex CLI not found (install with `pipx install openai-codex`).'
        )


class _Server:
    __slots__ = ('_proc', '_stdin', '_receive_thread', '_event_queue')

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
        self._receive_thread = threading.Thread(
            target=self._receive_loop, daemon=True)
        self._receive_thread.start()
        self._send({'method': 'initialized'})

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
            if recv.get('method') == method:
                return recv.get('params', {})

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
            'clientInfo': {'name': 'jev_router', 'version': '0.3.0'},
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

        # Wait for completion.
        completed = server.wait_for('turn/completed')
        if completed.get('turn', {}).get('id') != turn_id:
            raise RuntimeError('Turn ID mismatch')
        items = completed.get('turn', {}).get('items', [])
        agent = _find_agent_message(items)
        assistant_text = agent.get('text', '') if agent else ''
        tool_calls = [item for item in items
                      if item.get('type') == 'toolCall'
                      and item.get('toolCallType') == 'function']

        # Build OpenAI‑like response.
        choices = []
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
                        'arguments': json.dumps(item.get('function', {}).get('arguments', {}))
                    }
                } for item in tool_calls if item.get('function')]
            choices.append({
                'index': 0,
                'message': message,
                'finish_reason': 'stop'
            })

        usage = completed.get('turn', {}).get('tokenUsage', {})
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
        dynamic.append({
            'name': func.get('name'),
            'description': func.get('description', ''),
            'parameters': func.get('parameters', {}),
            'toolType': 'FunctionTool'
        })
    return dynamic


def _system_messages_from_body(body: dict) -> str:
    system = []
    for msg in body.get('messages', []):
        if msg.get('role') == 'system':
            system.append(msg.get('content', ''))
    return '\n\n'.join(system)


def _find_agent_message(items: List[dict]) -> Optional[dict]:
    for item in items:
        if item.get('type') == 'agentMessage':
            return item
    return None

import queue

def fetch_catalog(fallback):
    """Return a dict slug->model_info using codex app-server."""
    import logging, json, shutil, subprocess, threading, time, sys, signal
    LOG = logging.getLogger("jev.catalog")
    cli = shutil.which("codex")
    if not cli:
        return {}
    try:
        proc = subprocess.Popen(
            [cli, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, close_fds=True
        )
        if sys.platform != "win32":
            signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        out_queue = queue.Queue()
        def reader():
            try:
                for line in iter(proc.stdout.readline, ""):
                    try:
                        msg = json.loads(line)
                        if msg.get("type") == "models/list":
                            out_queue.put(msg.get("models", []))
                            return
                    except json.JSONDecodeError:
                        pass
            except (BrokenPipeError, OSError):
                pass
        th = threading.Thread(target=reader, daemon=True)
        th.start()
        proc.stdin.write(json.dumps({"type": "initialize", "capabilities": {"models": True}})+'\n')
        proc.stdin.flush()
        proc.stdin.write(json.dumps({"type": "models/list"})+'\n')
        proc.stdin.flush()
        time.sleep(0.8)
        try:
            models = out_queue.get(timeout=0.1)
        except queue.Empty:
            models = []
        proc.terminate()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if models:
            indexed = {m.get("slug"): m for m in models if isinstance(m, dict) and m.get("slug")}
            return indexed
        LOG.debug("Codex catalog empty; returning fallback")
        return {fallback: {"description": "Active Codex subscription (standalone)"}}
    except Exception as e:
        LOG.debug("Codex catalog fetch failed: %s", e)
        return {}
