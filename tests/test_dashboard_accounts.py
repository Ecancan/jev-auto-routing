"""Dashboard accounts: e-mail/password sign-in, password change, account admin,
full-config editing and the device sign-in runner."""
import io
import json
import os
import stat
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from routewise import dashboard_users, device_login, management, paths

from tests import test_management as tm

LOGIN = tm.LOGIN


class AccountHTTPTests(unittest.TestCase):
    # Reuse the HTTP harness without re-running ManagementHTTPTests' own tests.
    stop = tm.ManagementHTTPTests.stop
    request = tm.ManagementHTTPTests.request
    _set_hosts = tm.ManagementHTTPTests._set_hosts

    def setUp(self):
        tm.ManagementHTTPTests.setUp(self)
        management.THROTTLE = dashboard_users.LoginThrottle()
        management.SESSIONS.clear()

    def login(self, creds=LOGIN, headers=None):
        code, data, response_headers = self.request('/api/session', creds, auth=False, headers=headers)
        cookie = response_headers.get('Set-Cookie', '').split(';')[0]
        return code, json.loads(data or b'{}'), {'Cookie': cookie}

    def test_token_is_no_longer_a_dashboard_sign_in(self):
        code, _, _ = self.request('/api/session', {'token': self.handler.local_token}, auth=False)
        self.assertEqual(code, 401)
        # API clients keep using the bearer token.
        self.assertEqual(self.request('/api/config')[0], 200)

    def test_capability_matrix_is_a_signed_in_read(self):
        self.assertEqual(self.request('/api/matrix', auth=False)[0], 401)
        row = {'provider': 'openai-codex', 'model': 'gpt-x', 'available': True, 'quality': {'coding': 0.8},
               'imputed': [], 'blended_usd_per_m': 2.0, 'free': False, 'quota_cost': 0.4}
        paths.matrix_json().parent.mkdir(parents=True, exist_ok=True)
        paths.matrix_json().write_text(json.dumps({'generated_at': 1, 'workloads': ['coding'],
                                                   'benchmarks': {}, 'models': [row]}))
        code, data, _ = self.request('/api/matrix')
        self.assertEqual(code, 200)
        body = json.loads(data)
        self.assertEqual(body['models'], [row])
        self.assertEqual(body['workloads'], ['coding'])
        self.assertIn('pool_providers', body)
        self.assertIn('matrix_stale', body)

    def test_seeded_account_signs_in_and_is_asked_to_change_password(self):
        code, user, cookie = self.login()
        self.assertEqual(code, 200)
        self.assertEqual(user['email'], 'admin@routewise.local')
        self.assertTrue(user['must_change_password'])
        self.assertNotIn('hash', user)
        mode = stat.S_IMODE(os.stat(dashboard_users.users_file()).st_mode)
        self.assertEqual(mode, 0o600)
        self.assertNotIn(b'routewise"', dashboard_users.users_file().read_bytes())
        code, data, _ = self.request('/api/me', auth=False, headers=cookie)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data)['email'], 'admin@routewise.local')
        self.assertEqual(self.request('/api/config', auth=False, headers=cookie)[0], 200)
        # Bearer calls are not a person.
        self.assertEqual(self.request('/api/me')[0], 401)

    def test_email_is_case_insensitive_and_wrong_password_is_generic(self):
        self.assertEqual(self.login({'email': ' Admin@Routewise.Local ', 'password': 'routewise'})[0], 200)
        code, body, _ = self.login({'email': 'admin@routewise.local', 'password': 'nope-nope'})
        self.assertEqual(code, 401)
        code2, body2, _ = self.login({'email': 'ghost@example.com', 'password': 'nope-nope'})
        self.assertEqual(code2, 401)
        self.assertEqual(body['error']['message'], body2['error']['message'])

    def test_failed_sign_ins_are_throttled(self):
        for _ in range(5):
            self.assertEqual(self.login({'email': 'admin@routewise.local', 'password': 'bad-password'})[0], 401)
        self.assertEqual(self.login()[0], 429)

    def test_change_password_rotates_and_drops_other_sessions(self):
        _, _, first = self.login()
        _, _, second = self.login()
        body = {'current_password': 'wrong', 'new_password': 'a-much-better-one'}
        self.assertEqual(self.request('/api/account/password', body, auth=False, headers=first)[0], 403)
        body['current_password'] = 'routewise'
        body['new_password'] = 'short'
        self.assertEqual(self.request('/api/account/password', body, auth=False, headers=first)[0], 400)
        body['new_password'] = 'a-much-better-one'
        code, data, _ = self.request('/api/account/password', body, auth=False, headers=first)
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(data)['user']['must_change_password'])
        self.assertEqual(self.request('/api/me', auth=False, headers=first)[0], 200)
        self.assertEqual(self.request('/api/me', auth=False, headers=second)[0], 401)
        self.assertEqual(self.login()[0], 401)
        self.assertEqual(self.login({'email': 'admin@routewise.local', 'password': 'a-much-better-one'})[0], 200)
        # The bearer token cannot change a person's password.
        self.assertEqual(self.request('/api/account/password', body)[0], 401)

    def test_account_admin_add_reset_remove(self):
        _, _, cookie = self.login()
        add = {'action': 'add', 'email': 'ops@example.com', 'password': 'first-password'}
        code, data, _ = self.request('/api/users', add, auth=False, headers=cookie)
        self.assertEqual(code, 200)
        self.assertEqual([u['email'] for u in json.loads(data)['users']], ['admin@routewise.local', 'ops@example.com'])
        self.assertEqual(self.request('/api/users', add, auth=False, headers=cookie)[0], 400)
        self.assertEqual(self.request('/api/users', add)[0], 403)  # bearer is not a person
        _, _, ops = self.login({'email': 'ops@example.com', 'password': 'first-password'})
        reset = {'action': 'reset_password', 'email': 'ops@example.com', 'password': 'second-password'}
        self.assertEqual(self.request('/api/users', reset, auth=False, headers=cookie)[0], 200)
        self.assertEqual(self.request('/api/me', auth=False, headers=ops)[0], 401)
        self.assertEqual(self.request('/api/users', {'action': 'remove', 'email': 'admin@routewise.local'}, auth=False, headers=cookie)[0], 400)
        self.assertEqual(self.request('/api/users', {'action': 'remove', 'email': 'ops@example.com'}, auth=False, headers=cookie)[0], 200)
        code, data, _ = self.request('/api/users', auth=False, headers=cookie)
        self.assertEqual([u['email'] for u in json.loads(data)['users']], ['admin@routewise.local'])

    def test_whole_config_is_editable_and_validated(self):
        _, _, cookie = self.login()
        pool = {'subscriptions': [{'provider': 'openai-codex', 'credential': 'openai-codex'}],
                'target_share': {'openai-codex': 0.5, 'opencode-go': 0.5}, 'shortlist_size': 4,
                'per_subscription': 2, 'limit_used_soft': 0.5, 'limit_used_hard': 0.9,
                'cost_weight': {'simple': 0.4}}
        worker = {'enabled': True, 'workdir': '/home/hermes/claude-workspace', 'workloads': ['coding'],
                  'min_difficulty': 'hard', 'permission_mode': 'acceptEdits', 'allowed_tools': ['Read', 'Bash(git:*)'],
                  'disallowed_tools': [], 'max_turns': 30, 'timeout_seconds': 1800, 'model': '', 'pool_with_tools': True}
        body = {'pool': pool, 'claude_worker': worker, 'anthropic_direct': False,
                'matrix_refresh': {'max_age_seconds': 43200}}
        code, data, _ = self.request('/api/config', body, auth=False, headers=cookie)
        self.assertEqual(code, 200, data)
        saved = json.loads(self.handler.config_path.read_text())
        self.assertEqual(saved['pool']['shortlist_size'], 4)
        self.assertEqual(saved['claude_worker']['min_difficulty'], 'hard')
        self.assertIs(saved['claude_worker']['pool_with_tools'], True)
        self.assertIs(saved['anthropic_direct'], False)
        self.assertEqual(self.handler.cfg['matrix_refresh']['max_age_seconds'], 43200)
        bad = [
            {'pool': {**pool, 'target_share': {'openai-codex': 0.9}}},
            {'pool': {**pool, 'unknown': 1}},
            {'pool': {**pool, 'limit_used_soft': 0.99}},
            {'claude_worker': {**worker, 'permission_mode': 'yolo'}},
            {'claude_worker': {**worker, 'workloads': ['nope']}},
            {'claude_worker': {**worker, 'allowed_tools': ['rm -rf /']}},
            {'claude_worker': {**worker, 'model': 'gpt-6'}},
            {'claude_worker': {**worker, 'pool_with_tools': 'yes'}},
            {'anthropic_direct': 1},
            {'matrix_refresh': {'max_age_seconds': -1}},
        ]
        for patch_body in bad:
            self.assertEqual(self.request('/api/config', patch_body, auth=False, headers=cookie)[0], 400, patch_body)

    def test_remote_session_can_edit_allowed_hosts_but_not_lock_itself_out(self):
        name = 'rw-mac.tail1234.ts.net'
        self._set_hosts([name])
        _, _, cookie = self.login(headers={'Host': name})
        headers = {'Host': name, **cookie}
        self.assertEqual(self.request('/api/config', {'allowed_hosts': ['other.tail1234.ts.net']}, auth=False, headers=headers)[0], 400)
        code, _, _ = self.request('/api/config', {'allowed_hosts': [name, 'other.tail1234.ts.net']}, auth=False, headers=headers)
        self.assertEqual(code, 200)
        self.assertEqual(self.handler.cfg['allowed_hosts'], [name, 'other.tail1234.ts.net'])

    def test_system_info_and_machine_label(self):
        _, _, cookie = self.login()
        code, data, _ = self.request('/api/system', auth=False, headers=cookie)
        self.assertEqual(code, 200)
        info = json.loads(data)
        self.assertNotIn(self.handler.local_token, data.decode())
        self.assertEqual(len(info['token_fingerprint']), 12)
        self.assertEqual(self.request('/api/system', {'machine': 'bad/label'}, auth=False, headers=cookie)[0], 400)
        code, data, _ = self.request('/api/system', {'machine': 'agent-services'}, auth=False, headers=cookie)
        self.assertEqual(json.loads(data)['machine'], 'agent-services')
        self.assertEqual(json.loads(self.request('/api/stats', auth=False)[1])['identity']['machine'], 'agent-services')


class FakeProc:
    def __init__(self, lines, rc=0, on_exit=None):
        self.stdout = io.StringIO(''.join(lines))
        self.rc, self.on_exit = rc, on_exit

    def wait(self, timeout=None):
        if self.on_exit:
            self.on_exit()
        return self.rc

    def kill(self):
        self.rc = -9


class DeviceLoginTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        p = patch.object(paths, 'HOME', self.home)
        p.start(); self.addCleanup(p.stop)
        device_login._JOBS.clear()

    def wait_done(self, provider):
        for _ in range(100):
            if device_login.status(provider)['state'] in ('complete', 'failed', 'cancelled'):
                return device_login.status(provider)
            time.sleep(0.02)
        self.fail('job did not finish')

    def test_parses_codex_url_and_code(self):
        lines = ['Open this link\n', '   \x1b[94mhttps://auth.openai.com/codex/device\x1b[0m\n', '2. Enter this one-time code\n', '   ABCD-12345\n']
        job = device_login.start('openai-codex', runner=lambda *a, **k: FakeProc(lines))
        self.assertIn(job['state'], ('waiting', 'complete'))
        self.assertEqual(job['url'], 'https://auth.openai.com/codex/device')
        self.assertEqual(job['code'], 'ABCD-12345')
        self.assertEqual(self.wait_done('openai-codex')['state'], 'complete')

    def test_failed_codex_login_restores_previous_credentials(self):
        auth = self.home / '.codex' / 'auth.json'
        auth.parent.mkdir()
        auth.write_text('{"previous": true}')
        lines = ['https://auth.openai.com/codex/device\n', 'WXYZ-9876\n']
        job = device_login.start('openai-codex', runner=lambda *a, **k: FakeProc(lines, rc=1, on_exit=auth.unlink))
        done = self.wait_done('openai-codex')
        self.assertEqual(done['state'], 'failed')
        self.assertEqual(json.loads(auth.read_text()), {'previous': True})
        self.assertFalse(auth.with_name('auth.json.routewise-bak').exists())
        self.assertEqual(job['code'], 'WXYZ-9876')

    def test_opencode_console_url_with_code(self):
        line = 'Open https://opencode.ai/console/device?user_code=QWER-TYUI&client_id=x and confirm the code QWER-TYUI\n'
        job = device_login.start('opencode-go', runner=lambda *a, **k: FakeProc([line]))
        self.assertTrue(job['url'].startswith('https://opencode.ai/console/device'))
        self.assertEqual(job['code'], 'QWER-TYUI')

    def test_unknown_provider_rejected(self):
        with self.assertRaises(ValueError):
            device_login.start('anthropic')


class ThrottleTests(unittest.TestCase):
    def test_window_expires(self):
        t = dashboard_users.LoginThrottle(limit=2, global_limit=10, window=10)
        t.fail('a', now=100); t.fail('a', now=101)
        self.assertTrue(t.blocked('a', now=102))
        self.assertFalse(t.blocked('b', now=102))
        self.assertFalse(t.blocked('a', now=200))


if __name__ == '__main__':
    unittest.main()
