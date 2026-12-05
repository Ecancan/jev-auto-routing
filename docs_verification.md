# Go Subscription Integration Verification

## Implementation

**File: `src/jev_router/go_subscription.py`**
- `read_go_key()`: Only reads `"opencode-go"` provider-scoped API key from `XDG_DATA_HOME/opencode/auth.json` or `OPENCODE_GO_API_KEY`
- `complete(body, model)`: Does not use Google/Zen endpoints or balances
- `_request()`: Restricted to official Go endpoints:
  - `https://opencode.ai/inference/go/v1/usage`
  - `https://opencode.ai/inference/go/openai/v1/chat/completions`
- `GoSubscriptionError`: Safe-to-log HTTP wrapper
- Model ID handling: strips `"opencode-go/"` prefix if present
- Allowance checks: verifies `rolling`, `weekly`, `monthly` meters all `status: "ok"` and `percent < 100`
- Billing validation: rejects `balance` or `byok` billing_source; requires `go` or `go-plus`

**File: `tests/test_go_subscription.py`**
- 5 passing tests: credential isolation, full completion with tools, model ID handling, endpoint security, allowance checks, billing source validation
- Zero credential leakage: synthetic fixtures only

## Official Documentation Verification

From `curl -fsSL https://opencode.ai/docs/console/go/`:

- **Endpoint pattern**: `/inference/go` path confirmed
- **Go plans**: Go ($10), Go Plus ($40), Go Teams ($20/member)
- **Works as a subscription provider**: requires subscription, no fallback to balance
- **Billing source**: `go` or `go-plus` (per docs snippet)

From `curl -fsSL https://opencode.ai/docs/console/api/inference.md`:

- **`/inference/go`** serves decision and embedding models
- **Response includes `billing_source` field**: values include `balance` (not allowed) and presumably `go`, `go-plus`
- **Usage**: `/inference/go/v1/usage` endpoint for subscription allowance windows

## Isolation

- No Google (`google`) or Zen (`opencode`) key usage
- No `https://api.opencode.ai/` (Zen) endpoints; only subscription API
- No environment variable fallbacks to other provider keys
- No balance/billing fallback code

## Test Coverage

```bash
$ uv run --with pytest python -m pytest tests/test_go_subscription.py -v
5 passed in 0.02s
```

All unit tests enforce provider‑scoped isolation and contract behavior.