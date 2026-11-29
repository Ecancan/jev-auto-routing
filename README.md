# Jev Auto — local provider for Hermes and OpenCode

A loopback OpenAI Chat Completions service exposes **`auto`** as the sole model.
The UI/session keeps `auto`; the server calls OpenRouter Jev to choose a route.
`routes.json` controls the actual providers and models. The default subscription
route uses **Hermes's existing openai-codex OAuth** through its auxiliary
Chat→Responses adapter. Budget uses OpenRouter (DeepSeek v3.2 by default).
Premium Claude is disabled unless `premium_enabled` is explicitly enabled.

## Install (macOS/Linux machine with Hermes installed)

Copy this directory to the machine, authenticate Hermes with
`hermes auth add openai-codex`, then put `OPENROUTER_API_KEY` in that machine's
`$HERMES_HOME/.env` (never in the repo). Run:

```bash
python3 install.py --hermes --opencode    # choose either flag or both
./serve.sh                               # loopback 127.0.0.1:8766
```

The installer creates a 0600 local bearer token in `$HERMES_HOME/jev-auto-token`
and adds the matching `JEV_AUTO_API_KEY` to Hermes `.env`. OpenCode reads the
token via `{file:...}`; the Codex OAuth token stays with Hermes. It merges the
custom provider into OpenCode's existing config and does not change either
app's default model. The server only listens on loopback, rejects requests
without the bearer token, and uses Hermes's installed managed Python. On a
machine with only OpenCode and no Hermes installation, this Codex-backed
subscription route is unavailable; install Hermes there or change the route
policy/implementation.

**Choose:** Hermes `/model hermes-auto` (or `hermes chat -m hermes-auto -q ...`),
OpenCode `jev-auto/auto` in its model picker (or
`opencode run --standalone --model jev-auto/auto 'Hello'`). A manual model pick
opts out by leaving the local provider. No source hook is needed. Hermes
updates don't require reapplying `install_native.py`.

**Check:** `curl http://127.0.0.1:8766/health` and
`opencode models --standalone`; `python3 -m unittest -q test_router test_proxy`.
The server prints only route metadata, not prompt text or API keys. It uses
buffered Codex responses (streaming frames are emitted after the upstream
response finishes); OpenRouter passes through streaming tokens live.
OpenCode may issue multiple model requests per turn (e.g. title + agent).

On this Mac, `~/Library/LaunchAgents/com.local.jev-auto.plist` has been staged
but not activated because launchctl bootstrap is blocked inside the supervised
Hermes gateway. The service is currently started as a persistent Hermes
background process; for login auto-start, first stop that process on port 8766,
then run this *in your own Terminal*:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.local.jev-auto.plist
```

**Privacy/cost:** Auto sends up to the first 4,000 characters of each new user
message to OpenRouter's Jev Decisions API. Budget model inference sends the
full conversation to OpenRouter; subscription inference sends it to the
ChatGPT Codex backend. Do not choose Auto for confidential prompts. OpenRouter
credits are checked before paid inference, but this is not a spending cap.
The proxy identifies a conversation by its first user message unless clients
supply `X-Jev-Session`; two conversations with the same opening message could
share route affinity. Set a distinct session header in generic API clients.

The old `hermes_native.py` / `install_native.py` and OpenCode switchModel plugin
are legacy experiments; they are no longer installed in the active route.
## Dashboard

The proxy includes a self-hosted dashboard at `http://127.0.0.1:8766/dashboard` that shows:

- **Total model calls** (inferences)
- **Reported spend** (USD from OpenRouter)
- **Jev decisions** (routing + model choice)
- **Tokens processed** (input + output)
- **Daily cost flow** (last 30 days)
- **Routed models** by call count
- **Recent events** (last 100, no prompt text)

The dashboard fetches telemetry from the local SQLite ledger (`~/.hermes/jev-auto-usage.sqlite3`). No prompt content is ever stored; only usage metadata (tokens, cost, provider, model, workload status). The page auto-refreshes every 10 seconds and is styled for dark mode.

**Cost tracking**: For Jev decisions and OpenRouter model inference where the upstream includes a `usage` field with `cost`, the ledger records the cost. Codex/Subscription calls are tracked as tokens but without a dollar cost (since OAuth billing is separate). The ledger's known total is a **lower bound** of actual spend.

The dashboard is static HTML, secure (only loopback, CSP restricts sources), and shows the same data you can retrieve programmatically via `GET /api/stats` as JSON.