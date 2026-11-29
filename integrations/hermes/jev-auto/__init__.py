"""Jev Auto loopback provider. The visible model stays auto."""
from providers import register_provider
from providers.base import ProviderProfile

register_provider(ProviderProfile(
    name="jev-auto", display_name="Jev Auto (opt-in)",
    description="Local Jev router; routes upstream while retaining auto in the UI",
    base_url="http://127.0.0.1:8766/v1", auth_type="api_key",
    env_vars=("JEV_AUTO_API_KEY",),
    supports_health_check=False, supports_model_listing=False,
    fallback_models=("auto",), model_capabilities={"auto": {"supports_tools": True, "context_window": 100000}},
))
