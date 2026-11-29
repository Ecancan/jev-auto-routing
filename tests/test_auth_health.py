#!/usr/bin/env python3
import time
import unittest

from jev_router import auth_health


SAMPLE = """anthropic (1 credentials):
  #1  ANTHROPIC_TOKEN      api_key id=244e30 priority=0 env:ANTHROPIC_TOKEN auth failed authentication_error (401) (re-auth may be required)

openai-codex (1 credentials):
  #1  openai-codex-oauth-1 oauth   id=704f68 priority=0 device_code rate-limited (429) (3h 36m left)

opencode-go (1 credentials):
  #1  OPENCODE_GO_API_KEY  api_key id=dcb003 priority=0 env:OPENCODE_GO_API_KEY

openrouter (1 credentials):
  #1  OPENROUTER_API_KEY   api_key id=15c576 priority=0 env:OPENROUTER_API_KEY
"""


class AuthHealthTests(unittest.TestCase):
    def test_parses_each_provider_status(self):
        providers = auth_health._parse_auth_list(SAMPLE)
        self.assertFalse(providers["anthropic"]["ok"])
        self.assertFalse(providers["openai-codex"]["ok"])
        self.assertTrue(providers["opencode-go"]["ok"])
        self.assertTrue(providers["openrouter"]["ok"])

    def test_rate_limit_retry_after_matches_countdown(self):
        providers = auth_health._parse_auth_list(SAMPLE)
        now = time.time()
        expected = now + 3 * 3600 + 36 * 60
        self.assertAlmostEqual(providers["openai-codex"]["retry_after"], expected, delta=2)

    def test_auth_failure_without_countdown_gets_backoff(self):
        providers = auth_health._parse_auth_list(SAMPLE)
        now = time.time()
        self.assertAlmostEqual(providers["anthropic"]["retry_after"], now + auth_health.AUTH_FAIL_BACKOFF, delta=2)

    def test_is_available_true_for_healthy_and_unknown(self):
        providers = auth_health._parse_auth_list(SAMPLE)
        self.assertTrue(auth_health.is_available("opencode-go", providers))
        self.assertTrue(auth_health.is_available("some-other-provider", providers))

    def test_is_available_false_while_cooling_down(self):
        providers = auth_health._parse_auth_list(SAMPLE)
        self.assertFalse(auth_health.is_available("openai-codex", providers))
        self.assertFalse(auth_health.is_available("anthropic", providers))

    def test_is_available_true_once_cooldown_elapses(self):
        providers = auth_health._parse_auth_list(SAMPLE)
        providers["openai-codex"]["retry_after"] = time.time() - 1
        self.assertTrue(auth_health.is_available("openai-codex", providers))

    def test_multiple_credentials_one_healthy_wins(self):
        text = (
            "openai-codex (2 credentials):\n"
            "  #1  cred-a oauth id=aaa rate-limited (429) (0h 5m left)\n"
            "  #2  cred-b api_key id=bbb\n"
        )
        providers = auth_health._parse_auth_list(text)
        self.assertTrue(providers["openai-codex"]["ok"])

    def test_refresh_handles_subprocess_failure(self):
        def boom(*a, **k):
            raise OSError("no hermes binary")
        self.assertEqual(auth_health.refresh(run=boom), {})


if __name__ == "__main__":
    unittest.main()
