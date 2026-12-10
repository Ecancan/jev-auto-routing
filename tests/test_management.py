import copy
import http.client
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from routewise import management, ledger, proxy, router

LOGIN = {'email': 'admin@routewise.local', 'password': 'routewise'}


class ManagementHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'HERMES_HOME': str(self.home)})
        self.env.start(); self.addCleanup(self.env.stop)
        self.store = patch.object(management, 'STORE', self.home / 'credentials.json')
        self.store.start(); self.addCleanup(self.store.stop)
        management.SESSIONS.clear()
        management.THROTTLE = management.dashboard_users.LoginThrottle()
        class Handler(proxy.Handler):
            cfg = copy.deepcopy(router.read_config())
            key = ''
            local_token = 'test-local-token-only'
            states = {}
            config_path = self.home / 'routes.json'
            def log_message(self, *args):
                pass
        self.handler = Handler
        management.atomic_json(Handler.config_path, Handler.cfg)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join()

    def request(self, path, body=None, auth=True, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        h = {'Content-Type': 'application/json'}
        if auth:
            h['Authorization'] = 'Bearer ' + self.handler.local_token
        h.update(headers or {})
        conn.request('GET' if body is None else 'POST', path, None if body is None else json.dumps(body), h)
        response = conn.getresponse()
        status, data, response_headers = response.status, response.read(), dict(response.getheaders())
        conn.close()
        return status, data, response_headers

    def test_all_management_reads_require_auth_and_html_has_no_token(self):
        for path in ['/api/config', '/api/integrations/status', '/api/usage', '/api/usage?hours=168&by=model']:
            self.assertEqual(self.request(path, auth=False)[0], 401)
        status, data, _ = self.request('/api/usage?hours=48&by=model')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)['by'], 'model')
        self.assertEqual(self.request('/api/usage?hours=abc')[0], 400)
        # Read-only usage stats are public on loopback, but never cross-host.
        self.assertEqual(self.request('/api/stats', auth=False)[0], 200)
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.request('/api/stats', {}, auth=False)[0], 401)
        status, data, _ = self.request('/dashboard', auth=False)
        self.assertEqual(status, 200)
        self.assertNotIn(self.handler.local_token.encode(), data)
        self.assertNotIn(b'alert(', data)
        self.assertEqual(self.request('/health', auth=False)[0], 200)

    def _set_hosts(self, hosts):
        self.handler.cfg = {**self.handler.cfg, 'allowed_hosts': hosts}

    def test_allowed_host_is_exact_https_only_and_wildcards_are_rejected(self):
        name = 'rw-mac.tail1234.ts.net'
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': name})[0], 403)
        self._set_hosts([name])
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': name})[0], 200)
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': name + ':443'})[0], 200)
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': name + ':8766'})[0], 403)
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': 'x.' + name})[0], 403)
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': name, 'Origin': 'https://evil.example'})[0], 403)
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': name, 'Origin': 'https://' + name})[0], 200)
        # Management still needs the token on an allowed host.
        self.assertEqual(self.request('/api/config', auth=False, headers={'Host': name})[0], 401)
        self.assertEqual(self.request('/api/config', headers={'Host': name})[0], 200)

    def test_allowed_hosts_can_only_be_edited_from_loopback_and_are_validated(self):
        name = 'rw-mac.tail1234.ts.net'
        self._set_hosts([name])
        code, _, _ = self.request('/api/config', {'allowed_hosts': ['other.tail1234.ts.net']}, headers={'Host': name})
        self.assertEqual(code, 403)
        self.assertEqual(self.handler.cfg['allowed_hosts'], [name])
        for bad in (['*.ts.net'], ['10.0.0.1'], ['HOST.ts.net'], ['a.ts.net:443'], ['a.ts.net', 'a.ts.net'], 'a.ts.net', ['nodots'], ['a' * 64 + '.ts.net'], ['x%d.ts.net' % i for i in range(21)]):
            self.assertEqual(self.request('/api/config', {'allowed_hosts': bad})[0], 400, bad)
        code, data, _ = self.request('/api/config', {'allowed_hosts': [name, 'rw-earth.tail1234.ts.net']})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(self.handler.config_path.read_text())['allowed_hosts'], [name, 'rw-earth.tail1234.ts.net'])
        self.assertEqual(self.request('/api/config', {'allowed_hosts': []})[0], 200)
        self.assertEqual(self.request('/api/stats', auth=False, headers={'Host': name})[0], 403)

    def test_session_cookie_is_secure_only_on_allowed_host(self):
        name = 'rw-mac.tail1234.ts.net'
        self._set_hosts([name])
        _, _, local = self.request('/api/session', LOGIN, auth=False)
        self.assertNotIn('Secure', local['Set-Cookie'])
        code, _, remote = self.request('/api/session', LOGIN, auth=False, headers={'Host': name})
        self.assertEqual(code, 200); self.assertIn('; Secure', remote['Set-Cookie'])

    def test_session_cookie_and_cross_origin_and_host_denied(self):
        self.assertEqual(self.request('/api/session', {'email': 'admin@routewise.local', 'password': 'wrong-password'}, auth=False)[0], 401)
        code, _, headers = self.request('/api/session', LOGIN, auth=False)
        self.assertEqual(code, 200)
        cookie = headers['Set-Cookie']
        self.assertIn('HttpOnly', cookie); self.assertIn('SameSite=Strict', cookie)
        self.assertEqual(self.request('/api/config', auth=False, headers={'Cookie':cookie.split(';')[0]})[0], 200)
        for path in ['/api/config', '/api/session']:
            self.assertEqual(self.request(path, {}, headers={'Origin':'https://evil.example'})[0], 403)
        self.assertEqual(self.request('/api/config', headers={'Host':'evil.example'})[0], 403)
        self.assertEqual(self.request('/api/config', {}, auth=False)[0], 401)

    def test_config_persist_shared_preserve_unknown_clear_sessions(self):
        self.handler.cfg['extension'] = {'keep':123}
        self.handler.states['stale'] = {}
        routes = copy.deepcopy(self.handler.cfg['routes'])
        routes['budget']['model'] = 'test/model'
        code, _, _ = self.request('/api/config', {'routes':routes})
        self.assertEqual(code, 200)
        self.assertFalse(self.handler.states)
        cfg = json.loads(self.request('/api/config')[1])
        self.assertEqual(cfg['routes']['budget']['model'], 'test/model')
        self.assertEqual(cfg['extension'], {'keep':123})
        self.assertEqual(cfg, json.loads(self.handler.config_path.read_text()))
        self.assertIn('min_confidence', cfg); self.assertIn('allow_delegation', cfg)

    def test_invalid_config_never_written(self):
        original = self.handler.config_path.read_bytes()
        bad_values = [{'routes':{}}, {'premium_enabled':'yes'}, {'decision_model':'bad\nmodel'},
                      {'minimum_openrouter_balance_usd':-1}, {'model_selection':[]}, {'unknown':'bad'}]
        for body in bad_values:
            self.assertEqual(self.request('/api/config', body)[0], 400, body)
            self.assertEqual(original, self.handler.config_path.read_bytes())
        routes = copy.deepcopy(self.handler.cfg['routes'])
        if isinstance(routes['subscription'], list):
            routes['subscription'][0]['provider'] = 'unsupported-provider'
        else:
            routes['subscription']['provider'] = 'unsupported-provider'
        self.assertEqual(self.request('/api/config', {'routes':routes})[0], 400)
        self.assertEqual(self.request('/api/config', [1])[0], 400)

    def test_routing_and_free_fallback_flags_persist(self):
        body = {'routing_mode': 'legacy', 'fallback_free_only': True,
                'model_selection': {'budget': {'allow_free': True, 'minimum_context': 50000}}}
        self.assertEqual(self.request('/api/config', body)[0], 200)
        cfg = json.loads(self.request('/api/config')[1])
        self.assertEqual(cfg['routing_mode'], 'legacy')
        self.assertIs(cfg['fallback_free_only'], True)
        self.assertEqual(cfg['model_selection']['budget']['allow_free'], True)
        self.assertEqual(json.loads(self.handler.config_path.read_text()), cfg)
        # Invalid values are rejected and the file is left untouched.
        original = self.handler.config_path.read_bytes()
        for bad in ({'routing_mode': 'pool'}, {'routing_mode': 1},
                    {'fallback_free_only': 'yes'},
                    {'model_selection': {'budget': {'allow_free': 'yes'}}}):
            self.assertEqual(self.request('/api/config', bad)[0], 400, bad)
            self.assertEqual(original, self.handler.config_path.read_bytes())

    def test_key_validation_persistence_redaction_and_backend_failures(self):
        key = 'sk-or-v1-' + 'x'*40
        self.assertEqual(self.request('/api/integrations/openrouter', {'api_key':'bad'})[0], 400)
        with patch.object(management, 'verify_key', side_effect=OSError('secret')):
            code, data, _ = self.request('/api/integrations/openrouter', {'api_key':key})
        self.assertEqual(code, 502); self.assertNotIn(b'secret', data)
        self.assertFalse(management.STORE.exists())
        with patch.object(management, 'verify_key'):
            code, data, _ = self.request('/api/integrations/openrouter', {'api_key':key})
        self.assertEqual(code, 200); self.assertNotIn(key.encode(), data)
        self.assertEqual(self.handler.key, key)
        self.assertEqual(management.stored_key(), key)
        self.assertEqual(management.STORE.stat().st_mode & 0o777, 0o600)
        with patch.object(management, 'run', return_value=None):
            code, data, _ = self.request('/api/integrations/status')
        status = json.loads(data)
        self.assertEqual(status['openrouter']['state'], 'configured')
        self.assertFalse(status['openrouter']['verified'])
        self.assertNotIn(key.encode(), data)
        self.assertEqual(self.request('/api/integrations/openrouter', {'remove':True})[0], 200)
        self.assertFalse(self.handler.key)

    def test_cli_status_no_false_positive_and_no_secret_output(self):
        from types import SimpleNamespace as N
        with patch.object(management, 'run', return_value=N(returncode=0,stdout='Not Connected token-secret')):
            status = json.loads(self.request('/api/integrations/status')[1])
        self.assertFalse(status['openai-codex']['signed_in'])
        self.assertNotIn('token-secret', json.dumps(status))
        with patch.object(management, 'run', side_effect=lambda args: N(returncode=0,stdout='openai-codex logged in\n') if args[0]=='hermes' else None):
            status = json.loads(self.request('/api/integrations/status')[1])
        self.assertTrue(status['openai-codex']['signed_in'])
        self.assertFalse(status['claude-code']['signed_in'])

    def test_openrouter_transport_usage_auto_identity_and_errors(self):
        decision = {'route':'subscription','provider':'openrouter','model':'test/model','reason':'test'}
        self.handler.key = 'test-runtime-key'
        class Response(io.BytesIO):
            status = 200
        payload = {'id':'test','model':'test/model','choices':[], 'usage':{'prompt_tokens':7,'completion_tokens':2,'cost':.003}}
        with patch.object(proxy,'choose_route',return_value=decision), patch.object(proxy.urllib.request,'urlopen',return_value=Response(json.dumps(payload).encode())):
            code, data, _ = self.request('/v1/chat/completions', {'model':'auto','messages':[{'role':'user','content':'hello'}]})
        self.assertEqual(code,200)
        self.assertEqual(json.loads(data)['model'],'auto')
        snap = ledger.snapshot()
        self.assertEqual(snap['recent'][0]['access_mode'],'api')
        self.assertEqual(snap['recent'][0]['route'],'subscription')
        self.assertEqual(snap['recent'][0]['input_tokens'],7)
        self.assertAlmostEqual(snap['totals']['known_cost'],.003)
        with patch.object(proxy,'choose_route',return_value=decision), patch.object(proxy.urllib.request,'urlopen',side_effect=OSError('private detail')):
            code, data, _ = self.request('/v1/chat/completions', {'model':'auto','messages':[{'role':'user','content':'hello'}]})
        self.assertEqual(code,502); self.assertNotIn(b'private detail',data)
        self.assertEqual(ledger.snapshot()['recent'][0]['status'],'error')

    def test_streaming_transport_collects_reported_usage(self):
        self.handler.key = 'test-runtime-key'
        decision = {'route':'budget','provider':'openrouter','model':'test/model','reason':'test'}
        class Response(io.BytesIO):
            status = 200
        event = {'model':'test/model','choices':[], 'usage':{'prompt_tokens':8,'completion_tokens':3,'cost':.004}}
        stream = b'data: ' + json.dumps(event).encode() + b'\n\ndata: [DONE]\n\n'
        with patch.object(proxy,'choose_route',return_value=decision), patch.object(proxy.urllib.request,'urlopen',return_value=Response(stream)) as opener:
            code, data, headers = self.request('/v1/chat/completions', {'model':'auto','stream':True,'messages':[{'role':'user','content':'hello'}]})
        self.assertEqual(code,200); self.assertEqual(headers['Content-Type'],'text/event-stream')
        self.assertIn(b'"model": "auto"',data); self.assertIn(b'[DONE]',data)
        self.assertTrue(json.loads(opener.call_args.args[0].data)['stream_options']['include_usage'])
        self.assertEqual(ledger.snapshot()['recent'][0]['output_tokens'],3)

    def test_cookie_logout_and_disconnect_survive_reload(self):
        code, _, headers = self.request('/api/session', LOGIN, auth=False)
        cookie = {'Cookie':headers['Set-Cookie'].split(';')[0]}
        self.assertEqual(self.request('/api/logout',{},auth=False,headers=cookie)[0],200)
        self.assertEqual(self.request('/api/config',auth=False,headers=cookie)[0],401)
        self.assertEqual(self.request('/api/integrations/openrouter',{'remove':True})[0],200)
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'not-restored'}):
            self.assertEqual(proxy.openrouter_key(),'')

    def test_old_native_cli_never_runs_auth_as_prompt(self):
        from types import SimpleNamespace as N
        calls = []
        def run(args):
            calls.append(args)
            return N(returncode=0, stdout='Usage: claude [prompt]\nCommands:\n  update\n')
        with patch.object(management,'run',side_effect=run):
            status = json.loads(self.request('/api/integrations/status')[1])
        self.assertNotIn(['claude','auth','status'],calls)
        self.assertFalse(status['claude-code']['signed_in'])
        with patch.object(management,'run',side_effect=run), patch.object(management.shutil,'which',return_value='/bin/claude'), patch.object(management.subprocess,'run') as native:
            code, _, _ = self.request('/api/integrations/claude-subscription/connect',{})
        self.assertEqual(code,400)
        native.assert_not_called()

    def test_inference_backend_exception_is_json(self):
        decision = {'route':'subscription','provider':'openai-codex','model':'gpt-test','reason':'test'}
        # Every backend fails (no real subscription call may leak out of a unit test).
        with patch.object(proxy, 'choose_route', return_value=decision), patch.object(proxy,'codex_completion',side_effect=RuntimeError('private token')), \
             patch.object(proxy, 'subscription_completion', side_effect=RuntimeError('private token')):
            code, data, _ = self.request('/v1/chat/completions', {'model':'auto','messages':[{'role':'user','content':'hello'}]})
        self.assertEqual(code, 502)
        self.assertNotIn(b'private token', data)

    def test_connect_action_only_fixed_native_command(self):
        with patch.object(management.shutil,'which',return_value='/usr/local/bin/hermes'), patch.object(management.subprocess,'run') as run:
            code, _, _ = self.request('/api/integrations/openai-codex/connect', {'command':'rm -rf anything'})
        self.assertEqual(code,200)
        args = run.call_args.args[0]
        self.assertEqual(args[:2], ['osascript','-e'])
        self.assertIn('auth add openai-codex', args[2])
        self.assertNotIn('rm -rf', args[2])


class MigrationAndUsageTests(unittest.TestCase):
    def test_old_schema_rows_preserved_and_old_signature_supported(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {'HERMES_HOME':temp}):
            path = Path(temp)/'routewise-usage.sqlite3'
            db = sqlite3.connect(path)
            db.execute('CREATE TABLE events (id INTEGER PRIMARY KEY, ts INTEGER, session TEXT, kind TEXT, provider TEXT, model TEXT, workload TEXT, status TEXT, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, cost_basis TEXT)')
            db.execute("INSERT INTO events VALUES (1,1,'old','inference','openrouter','old/model','general','complete',1,2,.2,'reported')")
            db.commit(); db.close()
            ledger.record('s','inference','openai-codex','model','general','complete',{'prompt_tokens':3},'subscription')
            snap = ledger.snapshot()
            self.assertEqual(snap['totals']['calls'],2)
            self.assertEqual(snap['recent'][0]['access_mode'],'subscription')
            self.assertEqual(snap['recent'][1]['model'],'old/model')

    def test_real_decision_calls_both_recorded_no_synthetic_calls(self):
        cfg={**router.read_config(),'routing_mode':'legacy'}
        body={'messages':[{'role':'user','content':'test'}]}
        def resolve(prompt,sid,cfg,state,key,**kwargs):
            kwargs['usage_sink']({'cost':.01})
            state[sid]={'route':'budget','task':'test'}
            return {'route':'budget','provider':'openrouter','model':'test/model','reason':'jev'}
        def select(*args,**kwargs):
            kwargs['usage_sink']({'cost':.02})
            return 'test/model','jev_model'
        with patch.object(proxy.router,'resolve',side_effect=resolve), patch.object(proxy,'select_upstream',side_effect=select), patch.object(proxy,'record_event') as record:
            proxy.choose_route(body,{}, {},cfg,'key')
            self.assertEqual(record.call_count,2)
            self.assertEqual([call.args[-2]['cost'] for call in record.call_args_list],[.01,.02])


if __name__ == '__main__':
    unittest.main()


class ClaudeLimitsTests(ManagementHTTPTests):
    """Claude Code runs on the Claude plan: /api/limits shows it once."""

    def _limits(self, cfg_patch, data):
        self.handler.cfg = {**self.handler.cfg, **cfg_patch}
        seen = []

        def fake(providers=None, ttl=120):
            seen.append(tuple(providers))
            return {p: data[p] for p in providers if p in data}
        with patch.object(proxy, "real_limits", side_effect=fake), \
             patch.object(proxy.catalog, "openrouter_limits", return_value=None):
            code, body, _ = self.request("/api/limits")
        self.assertEqual(code, 200)
        return json.loads(body), seen[0]

    def test_claude_plan_is_reported_once_when_the_pool_has_claude(self):
        win = [{"label": "Claude 5h", "used_percent": 49.0, "reset_at": None}]
        cfg = {"pool": {"target_share": {"openai-codex": 0.5, "anthropic": 0.5}},
               "claude_worker": {"enabled": True}}
        out, asked = self._limits(cfg, {"anthropic": win, "claude-code": win, "openai-codex": []})
        self.assertNotIn("claude-code", asked)
        self.assertIn("anthropic", out)
        self.assertNotIn("claude-code", out)

    def test_worker_only_install_still_shows_the_claude_windows(self):
        win = [{"label": "Claude 5h", "used_percent": 10.0, "reset_at": None}]
        cfg = {"pool": {"target_share": {"openai-codex": 1.0}}, "claude_worker": {"enabled": True}}
        out, asked = self._limits(cfg, {"claude-code": win})
        self.assertIn("claude-code", asked)
        self.assertEqual(out["claude-code"], win)
