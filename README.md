# Jev Auto — local provider for Hermes and OpenCode

A loopback OpenAI Chat Completions service exposes **`auto`** as the sole model.
The UI/session keeps `auto`; the server calls OpenRouter Jev to choose a route.
`routes.json` controls the actual providers and models. The default subscription
route uses **Hermes's existing openai-codex OAuth** through its auxiliary
Chat→Responses adapter. Budget uses OpenRouter. Premium Claude is disabled
unless `premium_enabled` is explicitly enabled.

## Install

**AI agents:** follow [AGENTS.md](AGENTS.md) for a safe, reproducible installation and verification checklist. See [docs/architecture.md](docs/architecture.md) for Mermaid installation and request-flow diagrams.


Requires Python 3.9+ and — for the subscription route — a machine with Hermes
installed (`hermes auth add openai-codex`). Put `OPENROUTER_API_KEY` in that
machine's `$HERMES_HOME/.env`, never in the repo.

```bash
git clone https://github.com/Ecancan/jev-auto-routing.git
cd jev-auto-routing

python3 -m venv .venv && . .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .                # or: pip install -e '.[dev]' for tests

jev-router install --hermes --opencode   # either flag or both
jev-router                               # loopback 127.0.0.1:8766
```

`scripts/serve.sh` is the supervised entry point: it picks the exact Python
interpreter Hermes's own launcher uses (so the dependency closure and OAuth are
available), then runs the package. Use it from a LaunchAgent/systemd unit.

The installer creates a 0600 bearer token in `$HERMES_HOME/jev-auto-token`,
adds the matching `JEV_AUTO_API_KEY` to Hermes `.env`, and merges the custom
provider into OpenCode's config. It never changes either app's default model.
The server listens on loopback only, rejects requests without the bearer token,
and keeps the Codex OAuth token inside the Hermes process.

**Choose:** Hermes `/model hermes-auto`, OpenCode `jev-auto/auto`.
**Check:** `curl http://127.0.0.1:8766/health`, `jev-router --help`.

**Privacy/cost:** Auto sends up to the first 4,000 characters of each new user
message to OpenRouter's Jev Decisions API. Do not choose Auto for confidential
prompts. See `docs/` for the dashboard, porting and subscription-pool notes.

## Layout

```
src/jev_router/          the package (single source of truth for behaviour)
  paths.py               every on-disk location, in one place
  router.py              Jev decision core (stdlib only)
  proxy.py               loopback HTTP server, transport per route
  pool.py                subscription-pool scoring
  catalog.py             OpenRouter model catalog + benchmarks
  ledger.py              SQLite usage ledger
  auth_health.py         credential exhaustion tracking
  management.py          authenticated dashboard API
  install.py             provider registration
  setup_token.py         loopback bearer token
  cli.py                 jev-router {serve,route,install}
  data/                  tracked defaults: routes.example.json, dashboard.html (legacy fallback)
  data/dashboard/         committed React dashboard build (index.html + hashed assets)
dashboard/               React + TypeScript + Vite source for the dashboard (own package.json, not a runtime dependency)
scripts/                 serve.sh, build_matrix, smoke tests
tests/                   unit tests (python) + OpenCode plugin test (node)
deploy/                  LaunchAgent plist template, systemd unit
integrations/            Hermes provider plugin, OpenCode plugin
legacy/                  retired native-hook experiments (not installed)
docs/                    dashboard and operational notes
var/                     machine state, git-ignored (created on first run)
```

`var/` holds this machine's routing policy and generated artifacts:

| File | Origin | Committed |
|---|---|---|
| `var/routes.json` | copy of `routes.example.json`, then edited | no |
| `var/capability_matrix.{json,md}` | `scripts/build_matrix.py` | no |
| `var/dashboard-host.json` | hand-written machine label | no |

`JEV_ROUTER_VAR_DIR` relocates `var/`; `JEV_ROUTER_CONFIG`,
`JEV_ROUTER_MATRIX`, `JEV_ROUTER_STATE` and `HERMES_HOME` override the
individual paths. Every one of them is read in `paths.py`.

## Development

```bash
pip install -e '.[dev]'
pytest                                   # unit tests
node --test tests/test_plugin.mjs        # OpenCode plugin (needs npm install)
python scripts/build_matrix.py --no-probe
```

Two proxy tests import Hermes's own `agent` package to cover real account
limits; run them inside Hermes's interpreter (`scripts/serve.sh --print-python`)
with `~/.hermes/hermes-agent` on `PYTHONPATH`.

### Dashboard (React + TypeScript + Vite)

The dashboard UI lives in `dashboard/`, a separate frontend project — it is
never a runtime dependency of the Python package, only its *build output* is.

```bash
cd dashboard
npm ci
npm run typecheck && npm run lint && npm test && npm run build
npm run test:e2e        # Playwright, starts its own isolated server
```

`npm run build` writes `index.html` and hashed `assets/` straight into
`src/jev_router/data/dashboard/`; commit that output with the source change,
since `pip install -e .` ships it via `package-data` and never runs Node. See
[docs/README-dashboard.md](docs/README-dashboard.md) for the full command
reference, the serving/fallback behavior, and the API contract.
