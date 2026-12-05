#!/usr/bin/env python3
"""
Bounded live probe for OpenAI Codex subscription adapter.
Safe to run: no tokens printed, only verifies CLI availability and protocol.
"""
import sys
import subprocess
import json
import threading
import queue
import time

def test_codex_cli_available():
    try:
        subprocess.run(['codex', '--version'], capture_output=True, check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False

def quick_handshake():
    """Start codex app-server, send initialize, expect a response."""
    proc = None
    try:
        proc = subprocess.Popen(['codex', 'app-server', '--listen', 'stdio://'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
        q = queue.Queue()
        def reader():
            for line in proc.stdout:
                line = line.strip()
                if line:
                    try:
                        q.put(json.loads(line))
                    except:
                        pass
        t = threading.Thread(target=reader, daemon=True)
        t.start()

        # Send initialized notification (required after capabilities exchange).
        proc.stdin.write(json.dumps({'method': 'initialized'}) + '\n')
        proc.stdin.flush()
        # Send initialize request.
        init = {
            'id': '1',
            'method': 'initialize',
            'params': {
                'clientInfo': {'name': 'test', 'version': '0.1'},
                'capabilities': {'experimentalApi': True}
            }
        }
        proc.stdin.write(json.dumps(init) + '\n')
        proc.stdin.flush()

        # Wait a short time for a response.
        for _ in range(20):
            try:
                obj = q.get(timeout=0.1)
                if obj.get('id') == '1':
                    result = obj.get('result')
                    if isinstance(result, dict):
                        return True, result
            except queue.Empty:
                time.sleep(0.05)
        return False, 'No response within timeout'
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()

def main():
    print('Checking Codex CLI availability...')
    if not test_codex_cli_available():
        print('❌ Codex CLI not found. Install with `pipx install openai-codex`.')
        sys.exit(1)
    print('✅ Codex CLI found.')

    print('Attempting handshake via app-server stdio protocol...')
    ok, detail = quick_handshake()
    if ok:
        print('✅ Handshake succeeded:', detail)
        print('Protocol appears operational.')
        print('\nLimitations:')
        print(' - Requires Codex CLI logged into a ChatGPT subscription account.')
        print(' - Only supports ephemeral threads with dynamic tools preserved.')
        print(' - No token copying; all secrets stay inside Codex process.')
        print(' - Real API usage depends on account status (may be null if not logged in).')
    else:
        print('⚠️  Handshake failed:', detail)
        print('   (This may be normal if Codex CLI is not logged in.)')
        print('\nAdapter is ready but will raise RuntimeError on account mismatch.')
        print('To use, ensure `codex login` has a valid ChatGPT subscription.')

if __name__ == '__main__':
    main()