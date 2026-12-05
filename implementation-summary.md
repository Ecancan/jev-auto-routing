"""Summary: Investigated Anthropic subscription policy, built safe provider and tests.

## Findings

- **Policy**: Anthropic OAuth authentication is exclusively for purchasers of Claude Free, Pro, Max, Ultra, Team, Enterprise subscriptions and designed to support ordinary use of Claude Code and other native Anthropic applications. Third-party developers may not offer Claude.ai login into their own applications or route requests through subscription credentials on behalf of users.
  - Source: https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use (snapshot archived 2026-12-03).
- **Supported alternative**: OpenCode's Claude Agent integration runs Claude Code binary directly; it is a native agent workflow, not a generic Chat Completions transport.
  - Source: https://opencode.ai/docs/claude-agent.

## Implementation

- **src/jev_router/claude_subscription.py**:
  - Defines `ClaudeSubscriptionUnsupportedError` exception.
  - `complete(body, model)` raises error with actionable guidance: "Use the unmodified Claude Code binary with your own Anthropic sign-in, or OpenCode's documented Claude Agent integration".
  - No credential reading, I/O, or network calls.
  - No metered fallback; error propagation only.
  - Python 3.9+ guard to prevent accidental execution.

- **tests/test_claude_subscription.py**:
  - Verified rejection for all model/stream combinations.
  - Confirmed no side‑effects on request bodies; private prompts/tokens not leaked.
  - Ensured environment credentials do not bypass the boundary.
  - Proved error does not inspect untrusted payloads.

## Verification

- 10/10 unit tests pass (uv run python -m pytest tests/test_claude_subscription.py).
- Module imported successfully by proxy when provider == "anthropic".
- Snapshot preserved at `/Users/ecancan/.hermes/cache/scratch/anthropic-claude-oauth-policy-20261203.html`.

## Compliance

- No subscription OAuth tokens are read or routed.
- No OpenAI‑compatible inference is claimed; route yields explicit "unsupported" error.
- Guidance cites official Anthropic/OpenCode documentation.

## Files

- Created: src/jev_router/claude_subscription.py, tests/test_claude_subscription.py.
- Modified: src/jev_router/pool.py (added exclusion).
 - No credential files touched.

## Status

Claude subscription route built and tested; standalone Jev integration correctly disallowed per policy."""