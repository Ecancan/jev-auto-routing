"""Fail-closed boundary for standalone Claude subscription inference.

Anthropic permits users to sign into the unmodified Claude Code binary,
including when hosted by another product. That is not permission to reuse its
OAuth credentials in Routewise's OpenAI-compatible inference proxy. OpenCode's
Claude Agent integration runs Claude Code itself; it is not an API transport
that preserves an arbitrary Chat Completions tool loop. This module does not
launch that agent or pretend its output is an OpenAI completion.

Policy and supported alternatives (reviewed 2026-12-05):
https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use
https://platform.claude.com/docs/en/agent-sdk/quickstart
https://opencode.ai/docs/claude-agent

No credentials, SDKs, subprocesses, or network clients are used here. Explicit
API-key/cloud integrations require a separate, user-authorized metered route.
"""

import sys
from typing import Any, NoReturn, Union

# Guard against accidental invocation on the wrong machine.
if __name__ != "__main__" and sys.version_info < (3, 9):
    raise RuntimeError(
        "Claude subscription boundary requires Python 3.9+ "
        "and cannot be imported in a Python 2 compatibility shim."
    )


class ClaudeSubscriptionUnsupportedError(RuntimeError):
    """Subscription inference cannot safely serve this standalone route."""


def complete(body: Any, model: Union[str, None]) -> NoReturn:
    """Reject every request without inspecting or transforming its payload.

    This intentionally rejects tools, streaming, and plain text alike rather
    than silently dropping OpenAI request semantics or switching billing.
    Callers must propagate the error, not retry it on a metered provider.
    """
    raise ClaudeSubscriptionUnsupportedError(
        "Claude subscription inference is unsupported in Routewise's standalone "
        "OpenAI-compatible proxy. Anthropic does not permit third-party "
        "subscription credential routing. Use the unmodified Claude Code "
        "binary with your own Anthropic sign-in, or OpenCode's documented "
        "Claude Agent integration (which runs Claude Code); these are native "
        "agent workflows, not a replacement Chat Completions transport. "
        "Disable this Routewise route, or obtain Anthropic approval for a supported "
        "integration. No tokens are read or reused; no metered fallback is "
        "performed. See https://code.claude.com/docs/en/legal-and-compliance"
        "#authentication-and-credential-use and "
        "https://opencode.ai/docs/claude-agent ."
    )
