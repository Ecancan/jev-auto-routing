"""RETIRED. Opt-in Jev routing at Hermes turn admission, before prompt/transport construction.

Kept for reference only: the active design is the loopback provider (src/routewise/proxy.py),
which needs no Hermes source hook. See legacy/README.md.
No credentials are persisted here; secrets stay with Hermes and OpenRouter.
"""
from __future__ import annotations

import importlib.util
from contextlib import closing
import logging
import os
from pathlib import Path
import sqlite3

LOG = logging.getLogger("routewise.native")
ROUTER_PATH = Path(__file__).resolve().parents[1] / "src" / "routewise" / "router.py"
VIRTUAL_PROVIDER = "routewise"
VIRTUAL_MODEL = "auto"
DB_NAME = "jev-native-state.sqlite3"


def _router():
    spec = importlib.util.spec_from_file_location("routewise_core_native", ROUTER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _home():
    from hermes_constants import get_hermes_home
    return Path(get_hermes_home())


def _key(home):
    from agent.secret_scope import get_secret_str
    try:
        key = get_secret_str("OPENROUTER_API_KEY", "")
        if key:
            return key
    except Exception:
        pass
    env = home / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.startswith("OPENROUTER_API_KEY="):
                return line.partition("=")[2].strip().strip("\"'")
    return ""


def _connect(home):
    path = home / DB_NAME
    conn = sqlite3.connect(path, timeout=5)
    os.chmod(path, 0o600)
    conn.execute("CREATE TABLE IF NOT EXISTS routes (session_id TEXT PRIMARY KEY, route TEXT NOT NULL, task TEXT NOT NULL, expected_model TEXT NOT NULL, expected_provider TEXT NOT NULL)")
    return conn


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict) and part.get("type") == "text")
    return ""


def route_turn(agent, user_message):
    """Return a bounded delegation hint; inactive sessions are untouched.

    Manual switching to a different provider/model deactivates Auto. An explicit
    /model hermes-auto reactivates it. Only this opt-in mode sends text to Jev.
    """
    if getattr(agent, "is_subagent", False) or getattr(agent, "_parent_session_id", None):
        return ""
    sid = str(getattr(agent, "session_id", "") or "")
    if not sid:
        return ""
    home = _home()
    with closing(_connect(home)) as conn, conn:
        row = conn.execute("SELECT route, task, expected_model, expected_provider FROM routes WHERE session_id=?", (sid,)).fetchone()
        marker = agent.provider == VIRTUAL_PROVIDER and agent.model == VIRTUAL_MODEL
        if not marker and (not row or (agent.model, agent.provider) != (row[2], row[3])):
            if row:
                conn.execute("DELETE FROM routes WHERE session_id=?", (sid,))
            return ""
        previous = {"route": row[0], "task": row[1]} if row and not marker else None
        router = _router()
        cfg = router.read_config()
        state = {sid: previous} if previous else {}
        key = _key(home)
        prompt = _text(user_message)
        if not prompt.strip():
            # Image-only tasks cannot be classified by a text-only Jev decision.
            decision = {"route": "subscription", "provider": cfg["routes"]["subscription"]["provider"], "model": cfg["routes"]["subscription"]["model"], "execution_hint": "direct", "reason": "no_text", "session": sid}
            state[sid] = {"route": "subscription", "task": ""}
        else:
            decision = router.resolve(prompt, sid, cfg, state, key, credits_checker=router.openrouter_balance)
        from hermes_cli.model_switch import switch_model as resolve_switch
        from hermes_cli.config import get_compatible_custom_providers, load_config
        config = load_config()
        resolved = resolve_switch(
            decision["model"], agent.provider, agent.model,
            current_base_url=agent.base_url or "", current_api_key="",
            explicit_provider=decision["provider"],
            user_providers=config.get("providers"),
            custom_providers=get_compatible_custom_providers(config),
        )
        if not resolved.success:
            raise RuntimeError("Jev route failed model validation: " + resolved.error_message)
        # OpenRouter is Chat Completions; never inherit Codex's Responses mode.
        mode = "chat_completions" if decision["provider"] == "openrouter" else resolved.api_mode
        credential = key if decision["provider"] == "openrouter" else resolved.api_key
        if not credential:
            raise RuntimeError("Jev route missing credentials for " + decision["provider"])
        if (agent.provider, agent.model, agent.api_mode) != (decision["provider"], resolved.new_model, mode):
            agent.switch_model(resolved.new_model, decision["provider"], api_key=credential,
                               base_url=resolved.base_url, api_mode=mode,
                               capabilities=resolved.runtime_capabilities)
        next_state = state[sid]
        conn.execute("INSERT INTO routes(session_id,route,task,expected_model,expected_provider) VALUES (?,?,?,?,?) ON CONFLICT(session_id) DO UPDATE SET route=excluded.route,task=excluded.task,expected_model=excluded.expected_model,expected_provider=excluded.expected_provider",
                     (sid, next_state["route"], next_state["task"], agent.model, agent.provider))
        LOG.info("Jev routed session=%s to %s/%s reason=%s", sid, agent.provider, agent.model, decision["reason"])
        if decision["execution_hint"] == "parallel":
            return "Router suggestion: Consider up to two native subagents only for independent non-conflicting tasks; verify their results."
        if decision["execution_hint"] == "single":
            return "Router suggestion: Consider one subagent only for a concrete, self-contained specialist task."
    return ""
