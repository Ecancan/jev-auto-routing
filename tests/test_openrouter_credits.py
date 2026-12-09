"""OpenRouter credit/key entries for /api/limits."""
import io
import json

from routewise import catalog

CREDITS = {"data": {"total_credits": 31.98, "total_usage": 24.92}}
KEY = {"data": {"limit": None, "usage": 6.13, "usage_daily": 0.33, "usage_weekly": 0.58, "usage_monthly": 6.13,
                "free_model_daily_requests": {"used": 259, "limit": 1000, "remaining": 741}}}


def opener_for(credits=CREDITS, key=KEY, fail=()):
    def opener(req, timeout):
        name = req.full_url.rsplit("/", 1)[-1]
        if name in fail:
            raise OSError("down")
        return io.BytesIO(json.dumps(credits if name == "credits" else key).encode())
    return opener


def fresh():
    catalog._CREDIT_CACHE.update(ts=0.0, data=None)


def test_credit_free_quota_and_spend():
    fresh()
    out = catalog.openrouter_limits("k", ttl=0, opener=opener_for())
    by = {e["label"]: e for e in out}
    assert by["Credits"]["balance_usd"] == 7.06 and by["Credits"]["used_percent"] == 77.9
    assert by["Free models (daily)"]["detail"] == "259/1000" and by["Free models (daily)"]["used_percent"] == 25.9
    assert by["Key spend"]["spend_usd"]["month"] == 6.13
    assert "Key limit" not in by


def test_key_limit_when_set():
    fresh()
    key = {"data": {**KEY["data"], "limit": 10, "limit_remaining": 3.87, "limit_reset": "monthly"}}
    by = {e["label"]: e for e in catalog.openrouter_limits("k", ttl=0, opener=opener_for(key=key))}
    assert by["Key limit"]["used_percent"] == 61.3 and by["Key limit"]["balance_usd"] == 3.87


def test_fail_open_and_no_key():
    fresh()
    assert catalog.openrouter_limits("", ttl=0) is None
    assert catalog.openrouter_limits("k", ttl=0, opener=opener_for(fail=("credits", "key"))) is None
    fresh()
    only_key = catalog.openrouter_limits("k", ttl=0, opener=opener_for(fail=("credits",)))
    assert "Credits" not in {e["label"] for e in only_key}
