"""Static serving of the dashboard under /dashboard and /dashboard/<asset>.

Covers path safety (traversal, symlink escape, extension allowlist), MIME
types, caching headers, the strict CSP on the React build, and the legacy
single-file fallback when no build is shipped.
"""
import copy
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from jev_router import management, paths, proxy, router


class DashboardHTTPTests(unittest.TestCase):
    """Exercises the real shipped build (src/jev_router/data/dashboard)."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'HERMES_HOME': str(self.home)})
        self.env.start(); self.addCleanup(self.env.stop)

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

    def request(self, path, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        conn.request('GET', path, None, headers or {})
        response = conn.getresponse()
        status, data, response_headers = response.status, response.read(), dict(response.getheaders())
        conn.close()
        return status, data, response_headers

    def real_asset_rel_path(self):
        assets = paths.dashboard_dir() / 'assets'
        js = next(p for p in assets.iterdir() if p.suffix == '.js')
        return 'assets/' + js.name, js

    # -- the React build itself -------------------------------------------------

    def test_react_index_served_with_strict_csp_and_no_store(self):
        status, data, headers = self.request('/dashboard')
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'text/html; charset=utf-8')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(headers['Referrer-Policy'], 'no-referrer')
        csp = headers['Content-Security-Policy']
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn('unsafe-inline', csp.split('script-src')[1].split(';')[0])
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(data, paths.dashboard_index().read_bytes())

    def test_react_asset_served_with_mime_and_immutable_cache(self):
        rel, real_path = self.real_asset_rel_path()
        status, data, headers = self.request('/dashboard/' + rel)
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'text/javascript; charset=utf-8')
        self.assertEqual(headers['Cache-Control'], 'public, max-age=31536000, immutable')
        self.assertEqual(data, real_path.read_bytes())

    def test_favicon_is_not_marked_immutable(self):
        status, _, headers = self.request('/dashboard/favicon.svg')
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'image/svg+xml')
        self.assertNotIn('immutable', headers['Cache-Control'])

    def test_css_asset_served_with_correct_mime(self):
        assets = paths.dashboard_dir() / 'assets'
        css = next(p for p in assets.iterdir() if p.suffix == '.css')
        status, data, headers = self.request('/dashboard/assets/' + css.name)
        self.assertEqual(status, 200)
        self.assertEqual(headers['Content-Type'], 'text/css; charset=utf-8')
        self.assertEqual(data, css.read_bytes())

    # -- path safety --------------------------------------------------------

    def test_path_traversal_literal_dotdot_rejected(self):
        status, _, _ = self.request('/dashboard/../pyproject.toml')
        self.assertEqual(status, 404)

    def test_path_traversal_encoded_dotdot_rejected(self):
        status, _, _ = self.request('/dashboard/assets/%2e%2e/%2e%2e/pyproject.toml')
        self.assertEqual(status, 404)

    def test_missing_asset_is_404_not_500(self):
        status, _, _ = self.request('/dashboard/assets/does-not-exist.js')
        self.assertEqual(status, 404)

    def test_disallowed_extension_inside_build_dir_is_404(self):
        sneaky = paths.dashboard_dir() / 'sneaky.py'
        sneaky.write_text("print('should never be served')")
        self.addCleanup(sneaky.unlink)
        status, _, _ = self.request('/dashboard/sneaky.py')
        self.assertEqual(status, 404)

    def test_symlink_escaping_build_dir_is_404(self):
        outside = Path(self.temp.name) / 'secret.txt'
        outside.write_text('not for the browser')
        link = paths.dashboard_dir() / 'escape.html'
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unsupported on this filesystem')
        self.addCleanup(link.unlink)
        status, _, _ = self.request('/dashboard/escape.html')
        self.assertEqual(status, 404)

    def test_cross_host_denied_same_as_other_routes(self):
        status, _, _ = self.request('/dashboard', headers={'Host': 'evil.example'})
        self.assertEqual(status, 403)
        status, _, _ = self.request('/dashboard/favicon.svg', headers={'Host': 'evil.example'})
        self.assertEqual(status, 403)

    def test_no_secret_leaks_into_dashboard_html(self):
        _, data, _ = self.request('/dashboard')
        self.assertNotIn(self.handler.local_token.encode(), data)


class DashboardFallbackTests(unittest.TestCase):
    """Exercises the legacy single-file dashboard when no React build exists."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = patch.dict(os.environ, {'HERMES_HOME': str(self.home)})
        self.env.start(); self.addCleanup(self.env.stop)
        # Point the dashboard build dir at an empty directory, so index.html
        # is "missing" without touching the real shipped build on disk.
        self.missing_build = Path(self.temp.name) / 'no-build' / 'dashboard'
        self.dir_patch = patch.object(paths, 'dashboard_dir', return_value=self.missing_build)
        self.dir_patch.start(); self.addCleanup(self.dir_patch.stop)
        self.index_patch = patch.object(paths, 'dashboard_index', return_value=self.missing_build / 'index.html')
        self.index_patch.start(); self.addCleanup(self.index_patch.stop)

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

    def request(self, path, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        conn.request('GET', path, None, headers or {})
        response = conn.getresponse()
        status, data, response_headers = response.status, response.read(), dict(response.getheaders())
        conn.close()
        return status, data, response_headers

    def test_legacy_html_served_when_build_missing(self):
        status, data, headers = self.request('/dashboard')
        self.assertEqual(status, 200)
        self.assertEqual(data, paths.dashboard_html().read_bytes())
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertIn("script-src 'unsafe-inline'", headers['Content-Security-Policy'])
        self.assertNotIn(self.handler.local_token.encode(), data)
        self.assertNotIn(b'alert(', data)

    def test_asset_subpath_404s_without_a_build(self):
        status, _, _ = self.request('/dashboard/assets/index.js')
        self.assertEqual(status, 404)

    def test_both_missing_is_404_json(self):
        with patch.object(paths, 'dashboard_html', return_value=self.missing_build / 'dashboard.html'):
            status, data, headers = self.request('/dashboard')
        self.assertEqual(status, 404)
        self.assertEqual(headers['Content-Type'], 'application/json')
        self.assertIn('error', json.loads(data))


if __name__ == '__main__':
    unittest.main()
