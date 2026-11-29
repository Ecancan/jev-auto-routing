# Layout and conventions

## Why `src/`

A flat checkout put fifteen modules, eight test files and three shell scripts
in one directory, and every module found its data with
`Path(__file__).with_name(...)`. That coupled code to the checkout location and
made `routes.json`, `capability_matrix.json` and `dashboard.html` impossible to
tell apart: some were tracked, some were machine state, and all three looked
identical on disk.

The current layout separates three things that change for different reasons:

| Kind | Lives in | Tracked | Example |
|---|---|---|---|
| Behaviour | `src/jev_router/` | yes | `router.py`, `proxy.py` |
| Shipped defaults | `src/jev_router/data/` | yes | `routes.example.json` |
| Machine state | `var/`, `$HERMES_HOME`, `~/.config/jev-router` | no | `routes.json`, ledger |
| One-off operations | `scripts/` | yes | `build_matrix.py`, `serve.sh` |
| Verification | `tests/` | yes | `test_proxy.py` |
| Host wiring | `deploy/` | yes | plist template, systemd unit |

`src/` (not the repo root) means `import jev_router` only resolves when the
package is installed or `PYTHONPATH=src` is set. Tests can no longer pass by
accident because the working directory happened to be the source directory;
`conftest.py` sets the path explicitly.

## Import direction

```
cli -> proxy, router, install
proxy -> router, pool, catalog, ledger, auth_health, management, paths
management -> catalog, paths
router -> auth_health, paths
pool, catalog, ledger, auth_health -> paths (stdlib only otherwise)
paths -> (nothing)
```

`paths.py` is a leaf: no module may import it circularly, and no other module
may call `Path(__file__)` or `Path.home()` directly. Adding a new file
location means adding one function there, so relocating the install or a test
sandbox is a single change.

Relative imports (`from . import router`) keep the package self-contained and
make a stale top-level `router` module impossible to import by mistake.

## Configuration resolution order

1. Explicit CLI argument (`--config`, `--state`).
2. Environment override: `JEV_ROUTER_CONFIG`, `JEV_ROUTER_MATRIX`,
   `JEV_ROUTER_STATE`, `JEV_ROUTER_VAR_DIR`, `HERMES_HOME`.
3. `var/<name>` for machine files, `src/jev_router/data/<name>` for shipped
   defaults, `$HERMES_HOME` / `~/.config/jev-router` for per-user state.

A fresh checkout has no `var/`, so `router.read_config()` falls back to
`data/routes.example.json` and serving still starts. `install` and
`scripts/build_matrix.py` create `var/` on demand.

## Adding a module

- Put it in `src/jev_router/`, import siblings relatively.
- Take every path from `paths.py`; never build one from `__file__`.
- Keep the runtime stdlib-only. Hermes's dependency closure is available at
  runtime through `serve.sh`, but the package must import without it (the unit
  suite runs with a bare interpreter).
- Add the test under `tests/` as `test_<module>.py`; it will be discovered by
  `pytest` and `python -m unittest discover -s tests -t .`.

## Deploy targets

`scripts/serve.sh` is layout-agnostic: it puts `src/` on `PYTHONPATH` for a
checkout and does nothing for a site-packages install. Both deploy units call
it, so a restructure never needs a plist/systemd edit:

- macOS: `deploy/com.local.jev-auto.plist.template` -> `deploy/activate-launchagent.sh`
- Linux: `deploy/jev-proxy.service` -> `systemctl --user enable --now jev-proxy`

`WorkingDirectory` stays the install root (`~/jev-router`); only the script
path gained the `scripts/` segment.
