"""Client identification (machine via Tailscale, harness via headers) and the activity API."""
import json
import time
import unittest
from types import SimpleNamespace as N
from unittest.mock import patch

from routewise import clients, ledger, proxy

from tests import test_management as tm


def whois_runner(machine='ahmets-macbook-pro', os_name='macOS', rc=0):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return N(returncode=rc, stdout=json.dumps({'Node': {'ComputedName': machine, 'Name': machine + '.tail.ts.net.',
                                                            'Hostinfo': {'OS': os_name}}}))
    run.calls = calls
    return run


class HarnessTests(unittest.TestCase):
    def test_explicit_header_wins(self):
        self.assertEqual(clients.harness({'X-Routewise-Client': 'hermes/0.23.1', 'User-Agent': 'OpenAI/Python 2.54.0'}),
                         ('hermes', '0.23.1'))

    def test_user_agents_seen_in_the_wild(self):
        cases = {
            'opencode/latest/2.4.2/cli': ('opencode', '2.4.2'),
            'OpenAI/Python 2.54.0': ('python-openai', '2.54.0'),
            'curl/8.7.1': ('curl', '8.7.1'),
            'claude-cli/2.1.3 (external, cli)': ('claude-code', '2.1.3'),
            'SomeTool/1.0 extra': ('sometool', '1.0'),
            '': ('', ''),
        }
        for agent, expected in cases.items():
            self.assertEqual(clients.harness({'User-Agent': agent}), expected, agent)

    def test_header_values_are_sanitised(self):
        name, version = clients.harness({'X-Routewise-Client': 'evil<script>/1;DROP'})
        self.assertEqual((name, version), ('evilscript', '1DROP'))


class IdentifyTests(unittest.TestCase):
    def setUp(self):
        clients._CACHE.clear()

    def test_forwarded_for_trusted_only_from_loopback_and_cached(self):
        run = whois_runner()
        info = clients.identify({'X-Forwarded-For': '100.80.11.117'}, '127.0.0.1', runner=run)
        self.assertEqual(info['machine'], 'ahmets-macbook-pro')
        self.assertEqual(info['os'], 'macOS')
        self.assertEqual(info['address'], '100.80.11.117')
        clients.identify({'X-Forwarded-For': '100.80.11.117'}, '127.0.0.1', runner=run)
        self.assertEqual(len(run.calls), 1)
        # A non-loopback peer cannot pick its address with X-Forwarded-For.
        info = clients.identify({'X-Forwarded-For': '100.1.1.1'}, '100.113.60.108', runner=whois_runner('hermesagent', 'linux'))
        self.assertEqual(info['address'], '100.113.60.108')
        self.assertEqual(info['machine'], 'hermesagent')

    def test_direct_loopback_is_this_host_and_unknown_falls_back_to_hint(self):
        with patch.object(clients.socket, 'gethostname', return_value='agent-services.local'):
            self.assertEqual(clients.identify({}, '127.0.0.1')['machine'], 'agent-services')
        info = clients.identify({'X-Forwarded-For': '100.9.9.9', 'X-Routewise-Machine': 'laptop'}, '127.0.0.1',
                                runner=whois_runner(rc=1))
        self.assertEqual(info['machine'], 'laptop')


class ActivityAPITests(unittest.TestCase):
    stop = tm.ManagementHTTPTests.stop
    request = tm.ManagementHTTPTests.request

    def setUp(self):
        tm.ManagementHTTPTests.setUp(self)
        clients._CACHE.clear()

    def complete(self, headers):
        decision = {'route': 'budget', 'provider': 'openrouter', 'model': 'test/model', 'reason': 'test'}
        self.handler.key = 'test-runtime-key'

        class Response(__import__('io').BytesIO):
            status = 200
        payload = {'id': 'x', 'model': 'test/model', 'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2}}
        with patch.object(proxy, 'choose_route', return_value=decision), \
                patch.object(proxy.urllib.request, 'urlopen', return_value=Response(json.dumps(payload).encode())), \
                patch.object(clients, 'whois', side_effect=lambda a, runner=None: {'machine': {'100.80.11.117': 'mac', '100.113.60.108': 'earth'}[a], 'os': 'x'}):
            code, _, _ = self.request('/v1/chat/completions', {'model': 'auto', 'messages': [{'role': 'user', 'content': 'hi'}]},
                                      headers=headers)
        self.assertEqual(code, 200)

    def test_requests_are_tagged_and_filterable(self):
        self.complete({'X-Forwarded-For': '100.80.11.117', 'User-Agent': 'opencode/latest/2.4.2/cli'})
        self.complete({'X-Forwarded-For': '100.113.60.108', 'X-Routewise-Client': 'hermes/0.23.1'})
        self.complete({'X-Forwarded-For': '100.113.60.108', 'X-Routewise-Client': 'hermes/0.23.1'})
        code, data, _ = self.request('/api/activity', auth=False)
        self.assertEqual(code, 200)
        body = json.loads(data)
        self.assertEqual(body['total'], 3)
        top = body['events'][0]
        self.assertEqual((top['client_machine'], top['client_harness'], top['client_version']), ('earth', 'hermes', '0.23.1'))
        facets = {f['value']: f['count'] for f in body['facets']['machine']}
        self.assertEqual(facets, {'earth': 2, 'mac': 1})
        self.assertEqual({(c['machine'], c['harness'], c['calls']) for c in body['clients']}, {('earth', 'hermes', 2), ('mac', 'opencode', 1)})
        body = json.loads(self.request('/api/activity?machine=mac', auth=False)[1])
        self.assertEqual([e['client_harness'] for e in body['events']], ['opencode'])
        # The machine facet and the client summary still list every machine while filtered by machine.
        self.assertEqual({f['value'] for f in body['facets']['machine']}, {'mac', 'earth'})
        self.assertEqual({c['machine'] for c in body['clients']}, {'mac', 'earth'})
        body = json.loads(self.request('/api/activity?harness=hermes&limit=1', auth=False)[1])
        self.assertEqual(len(body['events']), 1)
        self.assertIsNotNone(body['next_before_id'])
        nxt = json.loads(self.request('/api/activity?harness=hermes&limit=1&before_id=%d' % body['next_before_id'], auth=False)[1])
        self.assertEqual(len(nxt['events']), 1)
        self.assertIsNone(nxt['next_before_id'])
        self.assertEqual(self.request('/api/activity?limit=abc', auth=False)[0], 400)
        self.assertEqual(self.request('/api/activity', auth=False, headers={'Host': 'evil.example'})[0], 403)

    def test_old_rows_without_client_read_as_empty(self):
        ledger.record('s', 'inference', 'openrouter', 'm/x', 'general', 'complete')
        body = json.loads(self.request('/api/activity?machine=', auth=False)[1])
        self.assertEqual(body['events'][0]['client_machine'], '')
        self.assertTrue(time.time() - body['events'][0]['ts'] < 60)


if __name__ == '__main__':
    unittest.main()
