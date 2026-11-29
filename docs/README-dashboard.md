# Local dashboard and integration management

Open `http://127.0.0.1:8766/dashboard` while the router is running. Authenticate locally with the existing Hermes `jev-auto-token` value using the password field. Never send that value, OAuth credentials, or API keys in chat. No token is embedded in the HTML. Management cookies last one hour, are HttpOnly/SameSite=Strict, and can be invalidated with **Yerel oturumu kapat**.

## Working controls

- **OpenRouter:** enter a newly supplied API key, validate it against OpenRouter's `/api/v1/key`, and save it atomically in `~/.config/jev-router/credentials.json` (0600; containing directory 0700). The key applies to new requests without a restart. Verify and remove controls are functional. Removal creates an explicit empty owned store, so an inherited environment key is not silently restored on restart. Existing Hermes/OpenCode secret stores are never modified. With no owned store, an inherited environment key or Hermes's public runtime credential resolver provides backward-compatible key lookup; credentials are not copied.
- **ChatGPT/Codex:** status is parsed from `hermes auth status openai-codex`. Connect opens the fixed `hermes auth add openai-codex` native flow in macOS Terminal only after a click. Inference still depends on the existing Hermes auxiliary adapter; CLI login is not live inference verification.
- **Claude subscription:** a modern native Claude CLI's `auth status` is checked only after `claude --help` confirms that an actual `auth` subcommand exists. Connect opens the fixed `claude auth login` command only when that capability is present. Old Claude versions can interpret unknown positional commands as prompts, so the dashboard blocks rather than pretending this works. The official experimental DirectSDK plugin exists, but no plugin/default was installed/changed and this router's Claude inference bridge is **not implemented or selectable**. Third-party Claude requests can draw paid extra usage; a subscription is not a promise of free generic API access.
- **Hermes gateway:** read-only `hermes gateway status`; a launchd PID is reported as process status, not inference health. Never restarts the gateway.
- **OpenCode:** read-only `opencode models --standalone` checks `jev-auto/auto` registration. Registration is not an inference test.
- **Routes:** edit provider, configured fallback model, Jev decision model, and the premium opt-in. Save merges with existing configuration, preserves unrelated fields, validates the complete required route set and supported provider/model syntax, atomically replaces `routes.json`, and clears shared session/catalog caches. Editing is not overwritten by the periodic refresh. Jev can still select a different eligible live-catalog model: the model field is a fallback, not a pin. Model syntax validation does not prove account entitlement.

API and subscription identity is derived from the **executed provider**, not a route named `subscription`. The current configuration has an OpenRouter provider under that route; it is API usage. Backend inference errors return an HTTP/SSE error and do not silently trigger paid inference failover. Existing decision/catalog fallback reasons are shown in the event table; no synthetic inference attempts are invented.

## Endpoints

All `/api/*` reads and mutations require a local bearer token or authenticated cookie, except session bootstrap. Loopback Host+bound-port validation and foreign-Origin rejection apply. The public HTML contains no data credentials; `/health` and `/v1/models` remain public capability probes.

- `POST /api/session` — `{ "token": "<local token>" }`; establishes the cookie.
- `POST /api/logout` — invalidates the current cookie session.
- `GET /api/config`, `POST /api/config` — read/patch editable route and policy configuration.
- `GET /api/integrations/status` — redacted configured/verified/unavailable states and verification limits.
- `POST /api/integrations/openrouter` — `{ "api_key": "<new key>" }` or `{ "remove": true }`.
- `POST /api/integrations/openrouter/verify` — verify the current runtime key; verification expires after five minutes and is not inference verification.
- `POST /api/integrations/openai-codex/connect`, `POST /api/integrations/claude-subscription/connect` — fixed allowlisted native Terminal login commands, never caller-supplied shell commands.
- `GET /api/stats` — totals, models, daily reported cost and last 100 usage events.

Configuration edits accept `routes`, `model_selection`, `decision_model`, `premium_enabled`, `minimum_openrouter_balance_usd`, `min_confidence`, and `allow_delegation`. Required routes are `subscription`, `budget`, and `premium`. Supported routed providers remain `openrouter` and `openai-codex`.

## Usage and privacy

Auto sends up to the first 4,000 characters of a user message to Jev/OpenRouter for decisions. API inference sends the full conversation to OpenRouter. Do not use Auto for confidential prompts.

The ledger under `$HERMES_HOME/jev-auto-usage.sqlite3` stores metadata, not prompt contents. Existing databases are upgraded additively without deleting rows, and the original positional `ledger.record(..., usage, cost_basis)` calling convention remains supported. Every actual Jev response is accounted for separately, including model-selection calls. OpenRouter SSE requests ask for usage; cost is only reported when supplied by the upstream. Codex has token accounting without an invented dollar cost. Known spend remains a lower bound. Dashboard refresh is every 30 seconds.

## Verification artifacts

Run from this project:

```sh
python3 -m unittest discover -v
python3 -m py_compile proxy.py management.py ledger.py router.py test_management.py
node --check artifacts/dashboard-script.js
```

`artifacts/unittest.txt` and `artifacts/verification.json` hold actual execution results. `artifacts/read-only-integration-probes.json` contains sanitized real CLI capability/status probes; its OpenRouter entry intentionally used an empty key and does **not** describe the live proxy's key state. No paid live inference or secret-store migration was performed during these tests. Unit/HTTP tests use temporary storage and mocked upstream responses, while the HTTP server/auth/persistence/streaming/ledger paths execute for real. Parent operator handles browser verification and the live router restart separately.

## Claude implementation references and local blocker

Official provider: `claude-subscription-directsdk-experimental`; install name `claude-subscription-directsdk`; minimum Hermes `0.21.4`. Reviewed official source commit `72eb3b87215e98d11cecfb26ca95b86be73b32de` at `NousResearch/hermes-official-plugins`, directory `claude-subscription-directsdk`. Its native stream-json implementation has dedicated tool/approval/usage handling and supports only a defined Chat Completions subset (for example `tool_choice=auto`), so a generic subprocess text wrapper would be incorrect.

This machine's PATH Claude Code was `1.0.24` when run with its matching Node directory. It does not expose a real `auth` subcommand; under the ambient Node `26.7.0`, even `claude --help` failed with a TypeError. A compatible native CLI and explicit login are prerequisites before implementing and verifying generic Claude tool-call bridging. No global CLI upgrade, plugin install, harness default change, service restart, or gateway restart was attempted.
