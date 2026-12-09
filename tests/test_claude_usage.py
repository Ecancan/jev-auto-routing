"""Claude usage surfaces: OAuth subscription windows vs Admin API.

No network: every fetch is driven through an injected opener double, and
no credential value ever appears in an assertion or error.
"""
import io
import json
import unittest
from unittest.mock import patch

from jev_router import claude_usage


def _fake_opener(payload, capture=None):
    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.close()

    def open_(request, timeout=None):
        if capture is not None:
            capture["url"] = request.full_url
            capture["headers"] = dict(request.header_items())
        return Resp(json.dumps(payload).encode())

    return open_


class OAuthWindowsTests(unittest.TestCase):
    def test_fraction_and_percent_and_model_scoped(self):
        windows, extra = claude_usage.oauth_windows({
            "five_hour": {"utilization": 0.42, "resets_at": "2026-12-09T05:00:00Z"},
            "seven_day": {"utilization": 63, "resets_at": "2026-12-15T00:00:00Z"},
            "seven_day_opus": {"utilization": 0.99, "resets_at": None},
            "extra_usage": {"is_enabled": True, "used_credits": 25.0,
                            "monthly_limit": 100.0, "currency": "USD"},
        })
        by_label = {w["label"]: w for w in windows}
        self.assertEqual(by_label["Current session"]["used_percent"], 42.0)
        self.assertEqual(by_label["Current session"]["scope"], "account")
        self.assertIsNotNone(by_label["Current session"]["reset_at"])
        self.assertEqual(by_label["Current week"]["used_percent"], 63.0)
        self.assertEqual(by_label["Opus week"]["scope"], "model")
        self.assertEqual(extra["used_percent"], 25.0)

    def test_missing_and_bool_values_skipped(self):
        windows, extra = claude_usage.oauth_windows(
            {"five_hour": {"utilization": True}})
        self.assertEqual(windows, [])
        self.assertIsNone(extra)

    def test_fetch_refuses_non_oauth_token_shapes_without_network(self):
        calls = []
        for bad in ("sk-ant-admin01-x", "sk-ant-api03-x", "sk-ant-svc-x", ""):
            out = claude_usage.fetch_oauth_usage(
                token=bad, opener=lambda *a, **k: calls.append(a))
            self.assertIsNone(out, bad)
        self.assertEqual(calls, [])

    def test_fetch_uses_oauth_endpoint_and_bearer(self):
        capture = {}
        opener = _fake_opener(
            {"five_hour": {"utilization": 10, "resets_at": None}}, capture)
        out = claude_usage.fetch_oauth_usage(token="sk-ant-oat-test", opener=opener)
        self.assertEqual(capture["url"], claude_usage.OAUTH_USAGE_URL)
        sent = {k.lower(): v for k, v in capture["headers"].items()}
        self.assertEqual(sent["authorization"], "Bearer sk-ant-oat-test")
        self.assertEqual(sent["anthropic-beta"], "oauth-2025-04-20")
        self.assertEqual(out["windows"][0]["used_percent"], 10.0)

    def test_fetch_fails_open_on_transport_error(self):
        def boom(*a, **k):
            raise OSError("down")

        self.assertIsNone(
            claude_usage.fetch_oauth_usage(token="sk-ant-oat-test", opener=boom))


class AdminApiTests(unittest.TestCase):
    def test_rate_limits_requires_admin_shaped_key(self):
        for bad in ("sk-ant-api03-x", "sk-ant-oat-x", ""):
            self.assertIsNone(claude_usage.fetch_rate_limits(admin_key=bad))
        capture = {}
        out = claude_usage.fetch_rate_limits(
            admin_key="sk-ant-admin01-test",
            opener=_fake_opener({"data": [], "next_page": None}, capture))
        self.assertIsNotNone(out)
        self.assertIn("/v1/organizations/rate_limits", capture["url"])

    def test_analytics_requires_admin_key_and_beta_header(self):
        self.assertIsNone(claude_usage.fetch_admin_analytics_usage(
            admin_key="sk-ant-api03-x",
            starting_at="2026-12-01T00:00:00Z", ending_at="2026-12-02T00:00:00Z"))
        capture = {}
        out = claude_usage.fetch_admin_analytics_usage(
            admin_key="sk-ant-admin01-test",
            starting_at="2026-12-01T00:00:00Z",
            ending_at="2026-12-08T00:00:00Z",
            group_by=("model",), time_bucket_width="1d",
            opener=_fake_opener({"data": [], "next_page": None}, capture))
        self.assertIsNotNone(out)
        self.assertIn("/v1/organizations/analytics/usage", capture["url"])
        self.assertIn("group_by%5B%5D=model", capture["url"])
        sent = {k.lower(): v for k, v in capture["headers"].items()}
        self.assertEqual(sent["anthropic-beta"], claude_usage.ANALYTICS_BETA)


class RealLimitsWiringTests(unittest.TestCase):
    def test_anthropic_windows_come_from_claude_usage_not_hermes(self):
        from jev_router import proxy

        proxy._LIMIT_CACHE.update(ts=0.0, data={}, key=None)
        fake = {"windows": [
                    {"label": "Current session", "used_percent": 40.0,
                     "reset_at": 123.0, "scope": "account"},
                    {"label": "Opus week", "used_percent": 99.0,
                     "reset_at": 123.0, "scope": "model"}],
                "extra_usage": {"used_percent": 10.0}}
        with patch("jev_router.claude_usage.fetch_oauth_usage", return_value=fake) as mocked, \
                patch("sys.modules", {}):
            data = proxy.real_limits(ttl=0, providers=("anthropic",))
        mocked.assert_called_once()
        labels = [w["label"] for w in data["anthropic"]]
        self.assertEqual(labels, ["Current session", "Extra usage"])


if __name__ == "__main__":
    unittest.main()
