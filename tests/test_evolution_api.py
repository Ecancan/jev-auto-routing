import copy
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from routewise import management, proxy, router
from routewise.evolution import classifier, store

SYNTHETIC_TRANSCRIPT_TEXT = "this is a totally invented synthetic transcript sentence for leak detection"


class EvolutionApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'HERMES_HOME': str(self.home)})
        self.env.start(); self.addCleanup(self.env.stop)
        self.store_patch = patch.object(management, 'STORE', self.home / 'credentials.json')
        self.store_patch.start(); self.addCleanup(self.store_patch.stop)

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

    def _seed_outcome(self, db, **kwargs):
        defaults = dict(positive_reasoning=False, reason_code='test', rubric_version=classifier.RUBRIC_VERSION)
        defaults.update(kwargs)
        store.upsert_outcome(db, **defaults)

    def test_requires_auth_same_as_other_management_endpoints(self):
        self.assertEqual(self.request('/api/evolution', auth=False)[0], 401)
        self.assertEqual(self.request('/api/evolution', auth=False, headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.request('/api/evolution')[0], 200)

    def test_live_turn_outcomes_reach_the_report(self):
        """Regression: live labels land in turn_outcomes; the report must read them, including today."""
        now = int(time.time())
        with store.connect() as db:
            for i, label in enumerate(['accepted', 'weak_accept', 'weak_accept', 'rejected', 'continued']):
                store.upsert_turn_outcome(db, turn_id=f'live-{i}', session='s', ts=now - 60,
                                          provider='openrouter', model='m1', workload='coding',
                                          label=label, source='implicit', reason_code='t')
        code, data, _ = self.request('/api/evolution?days=7&min_sample=2')
        self.assertEqual(code, 200)
        rows = json.loads(data)['rows']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['accepted'], 3)
        self.assertEqual(rows[0]['rejected_rework'], 1)
        self.assertEqual(rows[0]['unknown'], 1)
        self.assertAlmostEqual(rows[0]['first_pass_rate'], 0.75)

    def test_response_shape_matches_plan_exactly(self):
        now = int(time.time())
        day = 86400
        window_end = (now // day) * day
        with store.connect() as db:
            for i in range(3):
                self._seed_outcome(db, turn_id=f'acc-{i}', provider='openrouter', model='m1', workload='coding',
                                    label='accepted', answer_ts=window_end - 100)
            self._seed_outcome(db, turn_id='rej-0', provider='openrouter', model='m1', workload='coding',
                               label='rejected_rework', answer_ts=window_end - 100)
            for i in range(6):
                self._seed_outcome(db, turn_id=f'unk-{i}', provider='openrouter', model='m1', workload='coding',
                                    label='unknown', answer_ts=window_end - 100)
        code, data, _ = self.request('/api/evolution?days=7&min_sample=4')
        self.assertEqual(code, 200)
        payload = json.loads(data)
        self.assertEqual(list(payload.keys()), ['rows'])
        self.assertEqual(len(payload['rows']), 1)
        row = payload['rows'][0]
        expected_keys = {
            'provider', 'model', 'workload', 'accepted', 'rejected_rework', 'positive_reasoning',
            'unknown', 'unattributed', 'coverage', 'first_pass_rate', 'window_start', 'window_end',
            'prior_window', 'delta_pp', 'min_sample',
        }
        self.assertEqual(set(row.keys()), expected_keys)
        self.assertEqual(row['accepted'], 3)
        self.assertEqual(row['rejected_rework'], 1)
        self.assertEqual(row['unknown'], 6)
        self.assertAlmostEqual(row['first_pass_rate'], 0.75)
        self.assertAlmostEqual(row['coverage'], 0.4)
        self.assertEqual(row['min_sample'], 4)
        expected_prior_keys = {
            'accepted', 'rejected_rework', 'positive_reasoning', 'unknown', 'unattributed',
            'coverage', 'first_pass_rate', 'window_start', 'window_end',
        }
        self.assertEqual(set(row['prior_window'].keys()), expected_prior_keys)

    def test_no_transcript_or_prompt_text_ever_in_response(self):
        day = 86400
        window_end = (int(time.time()) // day) * day
        with store.connect() as db:
            self._seed_outcome(db, turn_id='t1', provider='openrouter', model='m1', workload='coding',
                                label='accepted', answer_ts=window_end - 10)
        # Also exercise the classifier on invented text that must never reach the API response.
        classifier.classify_first_answer([SYNTHETIC_TRANSCRIPT_TEXT])
        code, data, _ = self.request('/api/evolution')
        self.assertEqual(code, 200)
        self.assertNotIn(SYNTHETIC_TRANSCRIPT_TEXT.encode(), data)
        for word in ("synthetic", "transcript", "sentence", "invented"):
            self.assertNotIn(word.encode(), data)

    def test_null_first_pass_rate_and_insufficient_sample_paths(self):
        day = 86400
        window_end = (int(time.time()) // day) * day
        with store.connect() as db:
            for i in range(3):
                self._seed_outcome(db, turn_id=f'u-{i}', provider='openrouter', model='m2', workload='general',
                                    label='unknown', answer_ts=window_end - 10)
        code, data, _ = self.request('/api/evolution?min_sample=10')
        payload = json.loads(data)
        row = next(r for r in payload['rows'] if r['model'] == 'm2')
        self.assertIsNone(row['first_pass_rate'])
        self.assertIsNone(row['delta_pp'])

    def test_empty_store_returns_empty_rows(self):
        code, data, _ = self.request('/api/evolution')
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data), {'rows': []})


if __name__ == '__main__':
    unittest.main()
