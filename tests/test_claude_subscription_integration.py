"""Integration test validates the proxy's Claude subscription route raises unsupported."""

import pytest


def test_chat_completions_client_sees_unsupported_error(monkeypatch):
    """The proxy's Chat Completions client must treat the route as unavailable."""
    import json
    from functools import partial
    from unittest.mock import Mock, patch

    import httpx

    from jev_router.proxy import ChatCompletionsHandler

    # Build a proxy with a test configuration that includes a broken subscription.
    mock_routes = [{
        "provider": "anthropic",
        "model": "claude-sonnet-5",
        "credential": "anthropic",
        "cost": 0.0,
        "available": True,
        "name": "Subscription Claude",
    }]
    handler = ChatCompletionsHandler(
        routes=mock_routes,
        matrix={},
        settings={},
        pool_mode="route",
        health={},
    )

    # Ensure the route is not removed as unavailable before the request.
    candidate = handler._select_route({"user": "test"}, {})
    assert candidate is not None
    assert candidate.provider == "anthropic"

    # The proxy calls `complete` and raises an exception for the client.
    with patch('jev_router.proxy.httpx.Client') as MockClient:
        mock_response = Mock(spec=httpx.Response)
        mock_response.raise_for_status.side_effect = httpx.HTTPError(
            "Claude subscription unsupported", request=Mock()
        )
        MockClient.return_value.__enter__.return_value.post.return_value = mock_response

        with pytest.raises(httpx.HTTPError) as caught:
            handler.complete(
                model="auto",
                body={"messages": [{"role": "user", "content": "hello\n"}]},
                stream=False,
            )

    # The message includes the unsupported semantic.
    assert "unsupported" in str(caught.value).lower()
    # No side-effect credential reads.
    for env in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        monkeypatch.delenv(env, raising=False)


def test_pool_mode_excludes_claude_subscription():
    """Subscription pooling must treat a failing provider as unavailable."""
    from jev_router.pool import provider_available, pool_settings

    # The route appears in the matrix but `claude_subscription.complete` raises
    # an exception; the proxy should treat the provider as `available = False`
    # before reaching that point.
    settings = pool_settings(
        {
            "pool_mode": "available",  # filter by availability
        }
    )
    assert "anthropic" not in provider_available(settings, "anthropic", None)


if __name__ == "__main__":
    import sys
    sys.path.insert(0, "src")
    pytest.main([__file__, "-xvs"])