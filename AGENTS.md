# Agent installation guide

These instructions are for an AI coding agent or an operator installing Routewise. The server is a local OpenAI-compatible Chat Completions endpoint. It exposes **only** the model name `auto`; `auto` is the client-facing alias, not a guarantee of a particular upstream model.

## 1. Read before changing the machine

1. Read `README.md`, `pyproject.toml`, `src/routewise/paths.py`, `install.py`, `proxy.py`, and `data/routes.example.json`.
2. Inspect `git status --short`. Do not overwrite unrelated user changes.
3. Confirm Python 3.9+ and Git are available.
4. For the default routing policy, install Hermes Agent and authenticate the upstream providers using `hermes auth add <provider>`. The subscription route needs at least one configured subscription credential; OpenRouter's Jev Decisions API needs an OpenRouter key. Do not assume that a checked-in route is a credential.
5. Get permission before editing a real Hermes/OpenCode configuration or replacing a running service. Test first with an isolated `HERMES_HOME` and `ROUTEWISE_VAR_DIR`.

**Never print, commit, copy, or expose credentials, OAuth tokens, bearer tokens, `.env`, or machine-specific routing policy.** The installer creates `$HERMES_HOME/routewise-token` with mode 0600. Pass secrets through the existing secret store or environment; do not insert a token into a shell command, prompt, or documentation.

## 2. Install a clean checkout

Run from a directory the current user owns:

```sh
git clone https://github.com/Ecancan/routewise.git
cd routewise
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
python -m pytest
```

The package's declared runtime dependencies are intentionally empty. For the default subscription-pool policy, run the supplied `scripts/serve.sh`: it locates the Python interpreter and dependency closure used by the installed Hermes Agent. `routewise` inside a plain venv is sufficient for package checks, but is not proof that the configured upstreams work.

If `var/routes.json` is absent, the shipped `routes.example.json` is used. To make a persistent, machine-specific policy:

```sh
mkdir -p var
cp src/routewise/data/routes.example.json var/routes.json
```

Review this file before serving. Its defaults enable the `subscription_pool` routing mode, not just the simple three-route selector. Keep `premium_enabled: false` unless the user explicitly permits premium spending. Configure only providers actually present in `hermes auth list`.

## 3. Register the client without changing its default model

The Hermes integration installer requires a full checkout because it copies the plugin from `integrations/hermes/routewise/`.

```sh
routewise install --hermes
# Optional, only when OpenCode integration is requested:
# routewise install --opencode
```

For Hermes this:
- creates the loopback bearer token and writes `ROUTEWISE_API_KEY` into `$HERMES_HOME/.env` (without printing it);
- installs the `routewise` provider plugin;
- registers the **`hermes-auto` alias**, with provider `routewise` and model `auto`.

The installer deliberately does **not** change the default provider/model. Start/restart the Hermes process as appropriate after installing the plugin, then select `/model hermes-auto`. This is different from choosing Hermes's built-in `auto` provider. A clean-install smoke test should show the selected provider as `routewise`.

For unattended CLI testing, an explicit temporary endpoint can be supplied without changing the default:

```sh
hermes chat --provider routewise --base-url http://127.0.0.1:8766/v1 -m auto -q 'Reply OK.'
```

Use an isolated Hermes configuration and test instance for this check. Do not use a second agent/provider as a silent fallback when the requested test is specifically `routewise/auto`.

## 4. Start the router

Foreground (stop with Ctrl-C):

```sh
scripts/serve.sh
```

It listens on `127.0.0.1:8766`. `scripts/serve.sh -- --port <PORT>` selects another port for an isolated test; also use the matching client `base_url`.

For an existing login session on macOS, substitute the absolute checkout path in `deploy/com.local.routewise.plist.template` (placeholder: `__REPO__`), install the plist, then follow `deploy/activate-launchagent.sh`. On Linux, review `deploy/routewise.service` and adapt paths/interpreter to the machine before installing it. Do not blindly install a second service on a machine where port 8766 is already occupied.

Verify separately:
- `curl --fail http://127.0.0.1:8766/health` — server process is healthy.
- `curl --fail http://127.0.0.1:8766/v1/models` — model listing is available.
- `hermes chat` using `hermes-auto`/`auto`, and an actual completion — end-to-end routing works.

A healthy HTTP endpoint, a `200 /v1/models`, or passing unit tests alone does **not** prove that upstream inference works.

## 5. Isolated smoke test

Use a fresh temporary directory, not the user's live configuration. Give the test server its own port and `ROUTEWISE_VAR_DIR`; isolate `HERMES_HOME` unless a deliberately approved live-upstream test is needed. Initialize its local token with `HERMES_HOME=<test-home> python -m routewise.setup_token` before starting the test server. A noninteractive authenticated Chat Completions test should use the test token without echoing it. Check HTTP status, returned content, and logs without logging authorization headers.

Before finishing an installation, report which of these were actually exercised:
- clean checkout and editable package install;
- unit tests;
- provider registration;
- service health;
- an authenticated completion using the selected `auto` route;
- persistence across service restart, if the supervisor was installed.

## 6. Configuration, safety, and troubleshooting

- Machine configuration is in `var/routes.json` by default. `ROUTEWISE_CONFIG`, `ROUTEWISE_VAR_DIR`, `ROUTEWISE_MATRIX`, `ROUTEWISE_STATE`, and `HERMES_HOME` override paths; consult `src/routewise/paths.py` for the complete mapping.
- Do not expose the listener beyond loopback. Authentication protects the local API but does not make remote exposure safe.
- Auto routing sends up to the first 4,000 characters of each new user message to the routing decision backend. The default example includes OpenRouter Jev. Do not use Auto for confidential prompts without reviewing this behavior and the configured decision backends.
- **Missing credential / auth failure:** inspect non-secret provider status with `hermes auth list`; sign in using the provider's documented authentication flow. Never paste a credential into the repo.
- **Address already in use:** identify the existing listener; test on a different port rather than killing an unknown service.
- **Hermes cannot connect:** ensure the supervised server uses the same port as the provider's `base_url`, and restart/reload Hermes after adding the plugin.
- **`No eligible models` / missing matrix:** generate the machine-specific capability matrix with `python scripts/build_matrix.py` only after setting up its expected policy and inputs; do not commit generated `var/` artifacts.
- **Upstream quota failure:** the proxy can mark credentials temporarily unavailable and try configured failover. Inspect logs without dumping secrets.
- **Tests fail after modifying code:** run `python -m pytest` and report the actual failure. Do not change tests merely to hide a behavior regression.

## 7. Contribution rules for agents

- Keep implementation in `src/routewise/`; `legacy/` is not installed runtime code.
- Put new on-disk path logic in `src/routewise/paths.py`, not scattered through modules.
- Preserve the client-facing model `auto`, loopback binding, bearer authentication, and opt-in premium spending.
- Add tests for behavior changes. Do not commit credentials, `.env`, tokens, SQLite ledgers, session state, generated matrices, or `var/` contents.
- Do not claim a live integration was tested when only unit tests ran. Distinguish a test instance from the production service and never restart/replace production merely to make a smoke test convenient.
