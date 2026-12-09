"""Single source of truth for every on-disk location the router touches.

Nothing else in the package should build a path from ``__file__`` or
``Path.home()``; import it from here so a relocation (repo checkout ->
installed tree, ``HERMES_HOME`` override, test sandbox) only has one place
to change.

Layout, relative to the project root:

    src/routewise/data/routes.example.json     shipped defaults (tracked)
    var/routes.json                             machine config  (ignored)
    var/capability_matrix.{json,md}             generated      (ignored)
    var/dashboard-host.json                     machine label  (ignored)

Per-user state stays outside the checkout, under ``$HERMES_HOME`` or
``~/.config/routewise``, because it is not project content.
"""
from __future__ import annotations

import os
from pathlib import Path

# Anything not explicitly overridden lands in this directory. Kept as a
# function (not a constant) so tests that patch the environment are honoured.
HOME = Path.home()

# Pre-rename (Jev Auto) names. Read as fallbacks so an existing install keeps
# its token, ledger and config after `git pull`; new state uses the new names.
LEGACY_ENV_PREFIX = {"ROUTEWISE_": "JEV_ROUTER_"}
LEGACY_ENV = {"ROUTEWISE_API_KEY": "JEV_AUTO_API_KEY", "ROUTEWISE_GO_CONSOLE": "JEV_GO_CONSOLE"}


def env(name: str, default=None):
    """``ROUTEWISE_*`` wins; the pre-rename ``JEV_*`` spelling is still honoured."""
    if name in os.environ:
        return os.environ[name]
    legacy = LEGACY_ENV.get(name)
    if legacy is None:
        for new, old in LEGACY_ENV_PREFIX.items():
            if name.startswith(new):
                legacy = old + name[len(new):]
    if legacy and legacy in os.environ:
        return os.environ[legacy]
    return default


def _prefer(new: Path, old: Path) -> Path:
    """New location unless only the legacy one exists."""
    return old if (not new.exists() and old.exists()) else new


def hermes_home() -> Path:
    """Hermes state directory: plugins, .env, the proxy token and the ledger."""
    return Path(os.environ.get("HERMES_HOME", str(HOME / ".hermes")))


def config_dir() -> Path:
    """Router-owned state outside the project (credentials, session affinity)."""
    base = Path(os.environ.get("XDG_CONFIG_HOME", str(HOME / ".config")))
    return _prefer(base / "routewise", base / "jev-router")


def repo_root() -> Path:
    """Project checkout root, i.e. one level above ``src/``."""
    return Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    """Shipped, read-only defaults that travel with the package."""
    return Path(__file__).resolve().parent / "data"


def var_dir() -> Path:
    """Machine-specific generated files (git-ignored).

    ``ROUTEWISE_VAR_DIR`` relocates it, which is what the installed layout
    and the test sandbox use.
    """
    return Path(env("ROUTEWISE_VAR_DIR", str(repo_root() / "var")))


def routes_file() -> Path:
    return maybe_var("routes.json", "ROUTEWISE_CONFIG")


def routes_example() -> Path:
    return data_dir() / "routes.example.json"


def dashboard_html() -> Path:
    """Legacy single-file dashboard, kept as the fallback when the React
    build (``dashboard_dir()``) has not been built/shipped."""
    return data_dir() / "dashboard.html"


def dashboard_dir() -> Path:
    """React dashboard build output: ``index.html`` plus hashed ``assets/``."""
    return data_dir() / "dashboard"


def dashboard_index() -> Path:
    return dashboard_dir() / "index.html"


def dashboard_host() -> Path:
    return maybe_var("dashboard-host.json", "ROUTEWISE_DASHBOARD_HOST")


def matrix_json() -> Path:
    return maybe_var("capability_matrix.json", "ROUTEWISE_MATRIX")


def matrix_markdown() -> Path:
    return matrix_json().with_suffix(".md")


def state_dir() -> Path:
    """Where the ledger, proxy token and env file live.

    Existing Hermes installs keep using ``$HERMES_HOME`` (their plugin and
    OpenCode config already point there); a fresh standalone install uses
    the router-owned config directory.
    """
    if "HERMES_HOME" in os.environ or any((hermes_home() / n).exists() for n in ("routewise-token", "jev-auto-token")):
        return hermes_home()
    return config_dir()


def ledger_file() -> Path:
    return _prefer(state_dir() / "routewise-usage.sqlite3", state_dir() / "jev-auto-usage.sqlite3")


def token_file() -> Path:
    return _prefer(state_dir() / "routewise-token", state_dir() / "jev-auto-token")


def hermes_env_file() -> Path:
    return state_dir() / (".env" if state_dir() == hermes_home() else "env")


def session_state() -> Path:
    return Path(env("ROUTEWISE_STATE", str(config_dir() / "sessions.json")))


def credentials_store() -> Path:
    return config_dir() / "credentials.json"


def auth_health_cache() -> Path:
    return config_dir() / "auth_health.json"


def opencode_config() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", str(HOME / ".config"))) / "opencode" / "opencode.json"


def maybe_var(name: str, env_var: str) -> Path:
    """``env_var`` wins; otherwise ``var_dir()/name``.

    A pre-restructure install kept these files next to the flat modules, so
    that location is read (never written) when it is the only one present.
    """
    override = env(env_var)
    if override:
        return Path(override)
    path = var_dir() / name
    if path.exists():
        return path
    legacy = Path(__file__).resolve().parent / name
    return legacy if legacy.exists() else path


def ensure_var_dir() -> Path:
    path = var_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path
