# Local dashboard and integration management

Open `http://127.0.0.1:8766/dashboard` while the router is running. Sign in with the existing Hermes `jev-auto-token` value using the password field. Never send that value, OAuth credentials, or API keys in chat. The token is never written to `localStorage`; it is exchanged once at `POST /api/session` for an HttpOnly/SameSite=Strict cookie that lasts one hour and can be invalidated with **Sign out**.

The UI is a prebuilt React + TypeScript single-page app, committed under `src/jev_router/data/dashboard/` (`index.html` plus hashed `assets/`). The Python package stays dependency-free: nothing at runtime needs Node, npm, or a build step. If that build is missing, the server falls back to the legacy single-file `src/jev_router/data/dashboard.html` (kept for compatibility); see [Serving and fallback](#serving-and-fallback).

## Developing the dashboard

The source lives in `dashboard/`, a standalone Vite project with its own `package.json`/lockfile — it is never installed as a Python dependency.

```sh
cd dashboard
npm ci                 # install devDependencies (React, Vite, Vitest, Playwright, ...)
npm run dev             # local dev server with HMR, proxies nothing: point it at a running router separately
npm run typecheck       # tsc -b --noEmit
npm run lint            # oxlint
npm test                # vitest run: components, API client, settings-form validation
npm run build            # tsc -b && vite build -> writes src/jev_router/data/dashboard/
```

`npm run build` writes straight into the Python package's `data/` tree. Commit the resulting `index.html` and `assets/*` alongside the source change: `pyproject.toml`'s `package-data` ships `data/dashboard/*` and `data/dashboard/assets/*`, so `pip install -e .` needs no Node toolchain at all.

No CDN scripts, external fonts, or third-party runtime requests: the CSP is `connect-src 'self'` and the build must stay fully self-contained.

### End-to-end tests

```sh
cd dashboard
npx playwright install chromium   # once, downloads the pinned browser
npm run test:e2e
```

`playwright.config.ts` starts an isolated Python server itself (`e2e/fixtures/paths.ts` picks a fixture `HERMES_HOME`/`JEV_ROUTER_VAR_DIR` and an unused port), so e2e tests never touch the real `~/.hermes` state or the live LaunchAgent. The suite covers sign-in, overview render against seeded ledger data, activity-log filtering, a settings round-trip, a 401 path, and sign-out; it fails on any browser console error or CSP violation. Full-page screenshots at 1440 and 375px land in `artifacts/e2e/screenshots/` (git-ignored) for manual visual review.

## Working controls

- **OpenRouter:** enter a newly supplied API key, validate it against OpenRouter's `/api/v1/key`, and save it atomically in `~/.config/jev-router/credentials.json` (0600; containing directory 0700). The key applies to new requests without a restart. Verify and remove controls are functional. Removal creates an explicit empty owned store, so an inherited environment key is not silently restored on restart. Existing Hermes/OpenCode secret stores are never modified. With no owned store, an inherited environment key or Hermes's public runtime credential resolver provides backward-compatible key lookup; credentials are not copied.
- **ChatGPT/Codex:** status is parsed from `hermes auth status openai-codex`. Connect opens the fixed `hermes auth add openai-codex` native flow in macOS Terminal only after a click. Inference still depends on the existing Hermes auxiliary adapter; CLI login is not live inference verification.
- **Claude subscription:** a modern native Claude CLI's `auth status` is checked only after `claude --help` confirms that an actual `auth` subcommand exists. Connect opens the fixed `claude auth login` command only when that capability is present. Old Claude versions can interpret unknown positional commands as prompts, so the dashboard blocks rather than pretending this works. The official experimental DirectSDK plugin exists, but no plugin/default was installed/changed and this router's Claude inference bridge is **not implemented or selectable**. Third-party Claude requests can draw paid extra usage; a subscription is not a promise of free generic API access.
- **Hermes gateway:** read-only `hermes gateway status`; a launchd PID is reported as process status, not inference health. Never restarts the gateway.
- **OpenCode:** read-only `opencode models --standalone` checks `jev-auto/auto` registration. Registration is not an inference test.
- **Routes:** edit provider, configured fallback model, Jev decision model, premium opt-in, minimum OpenRouter balance, minimum confidence, and allow-delegation. Save merges with existing configuration, preserves unrelated fields, validates the complete required route set and supported provider/model syntax, atomically replaces `routes.json`, and clears shared session/catalog caches. Validation errors show inline next to the offending field instead of a generic banner. A 30-second background refresh never overwrites a field the operator is mid-edit on. Jev can still select a different eligible live-catalog model: the model field is a fallback, not a pin. Model syntax validation does not prove account entitlement.

API and subscription identity is derived from the **executed provider**, not a route named `subscription`. The current configuration has an OpenRouter provider under that route; it is API usage. Backend inference errors return an HTTP/SSE error and do not silently trigger paid inference failover. Existing decision/catalog fallback reasons are shown in the event table; no synthetic inference attempts are invented.

## Serving and fallback

`GET /dashboard` serves the React build's `index.html` when `src/jev_router/data/dashboard/index.html` exists, with `Cache-Control: no-store` (it names the current hashed asset filenames, so it must always be revalidated) and a tightened CSP (`script-src 'self'`, no `unsafe-inline` for scripts). `GET /dashboard/assets/<file>` serves the matching hashed asset with `Cache-Control: ...immutable` and a strict extension allowlist + MIME map; any traversal attempt, symlink escape, or extension outside the allowlist 404s, the same response a path that simply doesn't exist gets, so a prober learns nothing. `frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, the loopback Host check and the foreign-Origin rejection all still apply, same as every other route.

When the build directory is missing (a checkout that skipped `npm run build`, or a historical install), `/dashboard` falls back to the legacy single-file `data/dashboard.html`, serving it with its own looser CSP (it has inline `<script>`/`<style>`, since it predates the external-assets build). `tests/test_dashboard.py` covers both paths explicitly so the fallback can't silently rot.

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

Configuration edits accept `routes`, `model_selection`, `decision_model`, `premium_enabled`, `minimum_openrouter_balance_usd`, `min_confidence`, and `allow_delegation`. Required routes are `subscription`, `budget`, and `premium`. Supported routed providers remain `openrouter` and `openai-codex`. This contract is unchanged from the legacy dashboard; the React client's `src/api/client.ts` types every response and treats missing/null fields as absent rather than inventing defaults.

## Usage and privacy

Auto sends up to the first 4,000 characters of a user message to Jev/OpenRouter for decisions. API inference sends the full conversation to OpenRouter. Do not use Auto for confidential prompts.

The ledger under `$HERMES_HOME/jev-auto-usage.sqlite3` stores metadata, not prompt contents. Existing databases are upgraded additively without deleting rows, and the original positional `ledger.record(..., usage, cost_basis)` calling convention remains supported. Every actual Jev response is accounted for separately, including model-selection calls. OpenRouter SSE requests ask for usage; cost is only reported when supplied by the upstream. Codex has token accounting without an invented dollar cost. The dashboard shows reported spend as an explicit lower bound (unreported subscription calls are excluded from the total, not folded in as zero). Dashboard refresh is every 30 seconds.

## Verification

Python (full suite, from the repo root, inside the project's own venv):

```sh
python -m pip install -e '.[dev]'
pytest
```

Frontend (from `dashboard/`): `npm ci`, `npm run typecheck`, `npm run lint`, `npm test`, `npm run build`, then `npm run test:e2e` (see above). CI and local review should treat any regression in any of these as blocking; none of them talk to the real router, a live LaunchAgent, or a real credential store.

## Claude implementation references and local blocker

Official provider: `claude-subscription-directsdk-experimental`; install name `claude-subscription-directsdk`; minimum Hermes `0.21.4`. Reviewed official source commit `72eb3b87215e98d11cecfb26ca95b86be73b32de` at `NousResearch/hermes-official-plugins`, directory `claude-subscription-directsdk`. Its native stream-json implementation has dedicated tool/approval/usage handling and supports only a defined Chat Completions subset (for example `tool_choice=auto`), so a generic subprocess text wrapper would be incorrect.

This machine's PATH Claude Code was `1.0.24` when run with its matching Node directory. It does not expose a real `auth` subcommand; under the ambient Node `26.7.0`, even `claude --help` failed with a TypeError. A compatible native CLI and explicit login are prerequisites before implementing and verifying generic Claude tool-call bridging. No global CLI upgrade, plugin install, harness default change, service restart, or gateway restart was attempted.
