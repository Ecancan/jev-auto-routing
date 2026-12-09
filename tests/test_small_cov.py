"""Coverage tests for small jev_router modules.

Real signatures only; no network, no real HOME, no subprocesses.
"""
from __future__ import annotations

import importlib
import os
import runpy
import sys
from pathlib import Path

import pytest

import jev_router.cli as cli_mod
import jev_router.paths as paths_mod
from jev_router import setup_token
from jev_router.evolution import classifier, linkage
from jev_router.claude_subscription import ClaudeSubscriptionUnsupportedError, complete


# --------------------------------------------------------------------------- #

def test_main_guard(tmp_path, monkeypatch):
    """jev_router.__main__ executes cli.main and propagates SystemExit."""
    import jev_router.proxy as proxy_mod

    monkeypatch.setattr(proxy_mod, "main", lambda argv: 0)
    old_argv = sys.argv
    sys.argv = ["jev-router"]
    try:
        with pytest.raises(SystemExit) as exc:
            runpy.run_module("jev_router.__main__", run_name="__main__", alter_sys=True)
    finally:
        sys.argv = old_argv
    assert exc.value.code == 0


# cli --------------------------------------------------------------------------- #

def _patch_subcommand_mains(monkeypatch):
    for mod_name in ("proxy", "router", "install"):
        mod = __import__(f"jev_router.{mod_name}", fromlist=["main"])
        monkeypatch.setattr(mod, "main", lambda argv, _m=mod_name: f"called:{_m}")


@pytest.mark.parametrize(
    "argv,expected",
    [
        ([], "called:proxy"),
        (["serve"], "called:proxy"),
        (["serve", "-h"], 0),
        (["route"], "called:router"),
        (["install"], "called:install"),
        (["--session", "x"], "called:router"),
        (["--prompt-file", "f"], "called:router"),
        (["--harness", "h"], "called:router"),
        (["--run", "r"], "called:router"),
        (["--decision-only"], "called:router"),
        (["--hermes"], "called:install"),
        (["--opencode"], "called:install"),
        (["unknown"], "called:proxy"),
    ],
)
def test_cli_main_dispatch(argv, expected, monkeypatch, tmp_path):
    _patch_subcommand_mains(monkeypatch)
    result = cli_mod.main(argv)
    assert result == expected


def test_cli_serve_help_prints_and_returns_zero(monkeypatch, tmp_path, capsys):
    _patch_subcommand_mains(monkeypatch)
    assert cli_mod.main(["serve", "-h"]) == 0
    out = capsys.readouterr().out
    assert "jev-router" in out or "serve" in out


# setup_token ------------------------------------------------------------------ #

def _setup_token_paths(monkeypatch, tmp_path, env_exists=False, token_exists=False,
                       token_content="existing-token"):
    env_file = tmp_path / "env"
    token_file = tmp_path / "token"
    if env_exists:
        env_file.write_text("JEV_AUTO_API_KEY=stored-key\n")
    if token_exists:
        token_file.write_text(token_content + "\n")
    monkeypatch.setattr(setup_token.paths, "hermes_env_file", lambda: env_file)
    monkeypatch.setattr(setup_token.paths, "token_file", lambda: token_file)
    return env_file, token_file


def test_setup_token_generates_when_nothing_exists(monkeypatch, tmp_path, capsys):
    env_file, token_file = _setup_token_paths(monkeypatch, tmp_path)
    setup_token.main()
    assert "JEV_AUTO_API_KEY=" in env_file.read_text()
    assert token_file.exists()
    assert token_file.read_text().strip() == env_file.read_text().split("=", 1)[1].strip()
    assert oct(token_file.stat().st_mode & 0o777) == "0o600"
    assert "Local token installed; value withheld" in capsys.readouterr().out


def test_setup_token_reuses_env_key(monkeypatch, tmp_path):
    env_file, token_file = _setup_token_paths(
        monkeypatch, tmp_path, env_exists=True, token_exists=False
    )
    setup_token.main()
    assert env_file.read_text() == "JEV_AUTO_API_KEY=stored-key\n"
    assert token_file.read_text().strip() == "stored-key"


def test_setup_token_reuses_token_file(monkeypatch, tmp_path):
    env_file, token_file = _setup_token_paths(
        monkeypatch, tmp_path, env_exists=False, token_exists=True,
        token_content="token-file-key",
    )
    setup_token.main()
    assert env_file.read_text() == "JEV_AUTO_API_KEY=token-file-key\n"


def test_setup_token_mismatch_raises(monkeypatch, tmp_path):
    _setup_token_paths(
        monkeypatch, tmp_path, env_exists=True, token_exists=True,
        token_content="different-token",
    )
    with pytest.raises(RuntimeError, match="Proxy token mismatch"):
        setup_token.main()


# claude_subscription ----------------------------------------------------------- #

def test_claude_complete_always_rejects():
    with pytest.raises(ClaudeSubscriptionUnsupportedError):
        complete({"model": "x"}, "claude")


def test_claude_version_guard_raises_on_old_python(monkeypatch):
    orig = sys.version_info
    try:
        sys.version_info = (2, 7)
        if "jev_router.claude_subscription" in sys.modules:
            del sys.modules["jev_router.claude_subscription"]
        with pytest.raises(RuntimeError, match="Python 3.9+"):
            importlib.import_module("jev_router.claude_subscription")
    finally:
        sys.version_info = orig
        if "jev_router.claude_subscription" in sys.modules:
            del sys.modules["jev_router.claude_subscription"]
        import jev_router.claude_subscription  # noqa: F401


# classifier -------------------------------------------------------------------- #

def _cls(*msgs):
    return classifier.classify_first_answer(list(msgs))


def test_classify_empty_is_unknown():
    assert _cls().label == "unknown"
    assert _cls("", "   ").label == "unknown"


def test_classify_accept():
    r = _cls("that works great")
    assert r.label == "accepted"
    assert r.positive_reasoning is False


def test_classify_reject():
    r = _cls("this is wrong, redo it")
    assert r.label == "rejected_rework"


def test_classify_reasoning_praise_and_reject():
    r = _cls("mantikli ama yanlis, düzelt")
    assert r.label == "rejected_rework"
    assert r.positive_reasoning is True


def test_classify_reasoning_praise_only():
    r = _cls("good reasoning")
    assert r.label == "unknown"
    assert r.positive_reasoning is True


def test_classify_continue():
    assert _cls("devam").label == "unknown"


def test_classify_neutral():
    assert _cls("unrelated new topic").label == "unknown"


def test_classify_ambiguous_abstain():
    assert _cls("hangisi").label == "abstain"


def test_classify_correction_locks_rejection():
    # An explicit correction invalidates first-pass credit; later approval
    # approves the revision, not the original answer.
    r = _cls("yanlis", "tam istedigim bu")
    assert r.label == "rejected_rework"


def test_classify_duplicates_ignored():
    r = _cls("thanks", "thanks", "thanks")
    assert r.label == "accepted"


def test_classify_excluded_messages():
    assert _cls("> quoted reply").label == "unknown"
    assert _cls("[tool_result ...]").label == "unknown"
    assert _cls("[compacted history]").label == "unknown"
    assert _cls("[self_praise]").label == "unknown"


def test_classify_all_excluded_is_unknown():
    assert _cls("> a", "[tool_result b]").label == "unknown"


def test_matches_any_and_classify_message():
    assert classifier._matches_any((r"\bthanks\b",), "thanks")
    assert not classifier._matches_any((r"\bthanks\b",), "nope")
    assert classifier._classify_message("lgtm") == "accept"
    assert classifier._classify_message("calismiyor") == "reject"
    assert classifier._classify_message("mantikli") == "reasoning_praise"
    assert classifier._classify_message("devam") == "continue"
    assert classifier._classify_message("hangi cevap?") == "ambiguous"


def test_is_excluded():
    assert classifier._is_excluded("")
    assert classifier._is_excluded("   ")
    assert classifier._is_excluded("> quote")
    assert classifier._is_excluded("[tool_result x")
    assert not classifier._is_excluded("thanks")


# linkage ---------------------------------------------------------------------- #

def _rows(*items):
    return items


def test_join_coverage_full_attribution():
    # t1: exactly one complete row -> attributed. t2: two complete rows -> not.
    rows = _rows(
        {"kind": "inference", "status": "complete", "turn_id": "t1"},
        {"kind": "inference", "status": "complete", "turn_id": "t2"},
        {"kind": "inference", "status": "complete", "turn_id": "t2"},
        {"kind": "decision", "status": "complete", "turn_id": "t3"},
    )
    rep = linkage.join_coverage(rows)
    assert rep["inference_events"] == 3
    assert rep["without_turn_id"] == 0
    assert rep["turns_with_id"] == 2
    assert rep["attributed_turns"] == 1
    assert rep["unattributed_turns"] == 1
    assert rep["coverage"] == 0.5


def test_join_coverage_unattributed_multiple_complete():
    rows = _rows(
        {"kind": "inference", "status": "complete", "turn_id": "t1"},
        {"kind": "inference", "status": "complete", "turn_id": "t1"},
        {"kind": "inference", "status": "failed", "turn_id": "t2"},
    )
    rep = linkage.join_coverage(rows)
    assert rep["turns_with_id"] == 2
    assert rep["attributed_turns"] == 0
    assert rep["unattributed_turns"] == 2
    assert rep["coverage"] == 0.0


def test_join_coverage_without_turn_id_and_no_ids():
    rows = _rows(
        {"kind": "inference", "status": "complete", "turn_id": ""},
        {"kind": "inference", "status": "complete"},
    )
    rep = linkage.join_coverage(rows)
    assert rep["without_turn_id"] == 2
    assert rep["turns_with_id"] == 0
    assert rep["coverage"] is None


def test_join_coverage_non_inference_rows_only():
    rep = linkage.join_coverage(
        [_rows({"kind": "decision", "status": "complete", "turn_id": "t1"})[0]]
    )
    assert rep["inference_events"] == 0
    assert rep["coverage"] is None


def test_attributed_turn_ids():
    rows = _rows(
        {"kind": "inference", "status": "complete", "turn_id": "t1"},
        {"kind": "inference", "status": "complete", "turn_id": "t2"},
        {"kind": "inference", "status": "complete", "turn_id": "t2"},
        {"kind": "inference", "status": "failed", "turn_id": "t3"},
        {"kind": "inference", "turn_id": ""},
        {"kind": "decision", "status": "complete", "turn_id": "t4"},
    )
    assert linkage.attributed_turn_ids(rows) == {"t1"}


# paths ------------------------------------------------------------------------ #

def _set_home(monkeypatch, tmp_path):
    monkeypatch.setattr(paths_mod, "HOME", tmp_path)


def test_hermes_home_env_and_default(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    assert paths_mod.hermes_home() == tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "custom"))
    assert paths_mod.hermes_home() == tmp_path / "custom"


def test_config_dir_env_and_default(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert paths_mod.config_dir() == tmp_path / ".config" / "jev-router"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert paths_mod.config_dir() == tmp_path / "xdg" / "jev-router"


def test_repo_root_and_data_dir():
    # The checkout directory name is arbitrary (CI clones as the repo name);
    # identify the root by its contents instead.
    root = paths_mod.repo_root()
    assert (root / "pyproject.toml").is_file() and (root / "src").is_dir()
    assert paths_mod.data_dir().name == "data"


def test_var_dir_env_and_default(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.delenv("JEV_ROUTER_VAR_DIR", raising=False)
    assert paths_mod.var_dir() == paths_mod.repo_root() / "var"
    monkeypatch.setenv("JEV_ROUTER_VAR_DIR", str(tmp_path / "var"))
    assert paths_mod.var_dir() == tmp_path / "var"


def test_state_dir_prefers_hermes_home(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    hh = tmp_path / ".hermes"
    hh.mkdir(parents=True, exist_ok=True)
    # No jev-auto-token -> config_dir branch
    assert paths_mod.state_dir() == paths_mod.config_dir()
    (hh / "jev-auto-token").touch()
    assert paths_mod.state_dir() == hh
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "envhome"))
    assert paths_mod.state_dir() == tmp_path / "envhome"


def test_ledger_and_token_files(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    assert paths_mod.ledger_file() == paths_mod.config_dir() / "jev-auto-usage.sqlite3"
    assert paths_mod.token_file() == paths_mod.config_dir() / "jev-auto-token"


def test_hermes_env_file_name_branches(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.delenv("HERMES_HOME", raising=False)
    assert paths_mod.hermes_env_file().name == "env"
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "envhome"))
    assert paths_mod.hermes_env_file().name == ".env"


def test_session_state_and_credentials_and_health(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.delenv("JEV_ROUTER_STATE", raising=False)
    assert paths_mod.session_state() == paths_mod.config_dir() / "sessions.json"
    monkeypatch.setenv("JEV_ROUTER_STATE", str(tmp_path / "sessions.json"))
    assert paths_mod.session_state() == tmp_path / "sessions.json"
    assert paths_mod.credentials_store() == paths_mod.config_dir() / "credentials.json"
    assert paths_mod.auth_health_cache() == paths_mod.config_dir() / "auth_health.json"


def test_opencode_config_env_and_default(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert paths_mod.opencode_config() == tmp_path / ".config" / "opencode" / "opencode.json"


def test_maybe_var_env_override_and_legacy(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    override = tmp_path / "override.json"
    monkeypatch.setenv("JEV_ROUTER_CONFIG", str(override))
    assert paths_mod.maybe_var("routes.json", "JEV_ROUTER_CONFIG") == override
    monkeypatch.delenv("JEV_ROUTER_CONFIG", raising=False)
    # var path missing, legacy missing -> var path returned
    assert paths_mod.maybe_var("routes.json", "JEV_ROUTER_CONFIG") == paths_mod.var_dir() / "routes.json"


def test_maybe_var_var_path_exists(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    monkeypatch.delenv("JEV_ROUTER_CONFIG", raising=False)
    vdir = tmp_path / "custom-var"
    monkeypatch.setenv("JEV_ROUTER_VAR_DIR", str(vdir))
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "routes.json").write_text("{}")
    assert paths_mod.maybe_var("routes.json", "JEV_ROUTER_CONFIG") == vdir / "routes.json"


def test_ensure_var_dir_creates(monkeypatch, tmp_path):
    _set_home(monkeypatch, tmp_path)
    target = tmp_path / "brandnew-var"
    monkeypatch.setenv("JEV_ROUTER_VAR_DIR", str(target))
    assert not target.exists()
    result = paths_mod.ensure_var_dir()
    assert result == target
    assert target.is_dir()
