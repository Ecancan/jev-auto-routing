# Retired: native Hermes turn hooks

These files patched Hermes's own `agent/turn_context.py` to switch the session
model before each turn. They are **not installed** and are kept only as a
record of the earlier design.

Why retired: switching the real model per turn made the visible model identity
change, so "Auto" could not stay selected. The active design is a loopback
OpenAI-compatible provider (`src/jev_router/proxy.py`) that keeps the host bound
to `auto` and decides at the HTTP boundary.

| File | Was |
|---|---|
| `hermes_native.py` | the `route_turn()` hook body, symlinked into `agent/jev_native.py` |
| `install_native.py` | re-applied the two call sites after a Hermes update |
| `hermes_auto.py` | standalone CLI loop that routed then launched `hermes chat` |

`hermes_auto.py` still works as a one-off CLI (`python legacy/hermes_auto.py -q ...`)
but `jev-router route` replaces it.
