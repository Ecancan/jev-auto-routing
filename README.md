# Routewise — Self-Hosted OpenAI-Compatible LLM Router for Codex, Claude Code and OpenCode Go

**Routewise** routes every prompt from your AI coding agents to the best subscription you already pay
for — **ChatGPT Codex**, **Claude Code** or **OpenCode Go** — and falls back to **OpenRouter** when a plan
hits its limit. Clients such as **Hermes Agent** and **OpenCode** see one OpenAI-compatible model, `auto`;
Routewise decides where each turn runs.

- **One endpoint for every agent:** `/v1/chat/completions` with streaming and tool calls, model `auto`.
- **Subscription-first routing:** prompts are classified (workload, difficulty) and sent to a subscription
  with remaining quota; limits and auth errors fail over automatically.
- **Claude Code worker:** hard coding/agentic tasks run in the official `claude` CLI with its own tools; the
  report returns to your agent, and the next prompt is routed again.
- **Cost guard:** optional free-only fallback uses OpenRouter models with a verified zero price, never a
  paid model by surprise.
- **Private by design:** listens on loopback; publish it to your machines with Tailscale, bearer token
  required. Vendor logins stay on the server.
- **Usage dashboard:** routing decisions, reasons, tokens and reported spend per provider.

## Get started

- **Server setup (recommended):** [Self-hosted subscription router setup guide](docs/guides/self-hosted-subscription-router-setup.md)
  — install on a Linux server, connect Codex, Claude Code, OpenCode Go and OpenRouter, publish with
  Tailscale and connect Hermes Agent or OpenCode.
- **Architecture:** [docs/architecture.md](docs/architecture.md) · **Claude Code worker:** [docs/claude-worker.md](docs/claude-worker.md)
  · **OpenCode Go credentials:** [docs/opencode-go-console.md](docs/opencode-go-console.md)
- **AI agents installing Routewise:** follow [AGENTS.md](AGENTS.md).

Quick local run (loopback only):

```bash
git clone https://github.com/Ecancan/routewise.git && cd routewise
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
mkdir -p var && cp src/routewise/data/routes.example.json var/routes.json
.venv/bin/python -m routewise.setup_token
OPENROUTER_API_KEY=... scripts/serve.sh          # http://127.0.0.1:8766/health
```

> Install from Git. The unrelated `routewise` package on PyPI is not this project.

**Privacy:** the first 4,000 characters of each new prompt are sent to the routing decision model
(OpenRouter `typesafe/jev-1.13` by default); the full conversation goes to the provider that serves the
turn. Don't use `auto` for confidential prompts.

**Upgrading from "Jev Auto":** old names keep working — `JEV_ROUTER_*`/`JEV_AUTO_API_KEY` environment
variables, `~/.config/jev-router`, `jev-auto-token`, `jev-auto-usage.sqlite3` and the `X-Jev-Session` /
`X-Jev-Turn` headers are read when the new ones are absent.

## Layout

```
src/routewise/          the package (single source of truth for behaviour)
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
  cli.py                 routewise {serve,route,install}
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

`ROUTEWISE_VAR_DIR` relocates `var/`; `ROUTEWISE_CONFIG`,
`ROUTEWISE_MATRIX`, `ROUTEWISE_STATE` and `HERMES_HOME` override the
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
`src/routewise/data/dashboard/`; commit that output with the source change,
since `pip install -e .` ships it via `package-data` and never runs Node. See
[docs/README-dashboard.md](docs/README-dashboard.md) for the full command
reference, the serving/fallback behavior, and the API contract.
