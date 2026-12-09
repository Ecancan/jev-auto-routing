"""Coverage tests for install, ledger, matrix_refresh, go_subscription.

Real signatures only; no network, no real HOME, no subprocesses.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from pathlib import Path
from unittest import mock

import pytest

import jev_router.install as install_mod
import jev_router.ledger as ledger_mod
import jev_router.matrix_refresh as matrix_refresh_mod
import jev_router.go_subscription as go_mod
import jev_router.setup_token as setup_token_mod
from jev_router.go_subscription import GoSubscriptionError


# --------------------------------------------------------------------------- #
# install


def test_install_no_args_errors(monkeypatch):
    monkeypatch.setattr(setup_token_mod, "main", lambda: None)
    with pytest.raises(SystemExit):
        install_mod.main([])


def test_install_hermes_branch(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(setup_token_mod, "main", lambda: calls.append("token"))
    monkeypatch.setattr(install_mod.paths, "token_file", lambda: tmp_path / "token")
    monkeypatch.setattr(
        install_mod.shutil, "copy2", lambda src, dst: calls.append(("copy", str(src), str(dst)))
    )
    monkeypatch.setattr(install_mod.subprocess, "run", lambda cmd, **kw: calls.append(("sub", list(cmd))))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    install_mod.main(["--hermes"])
    assert "token" in calls
    assert any(c[0] == "copy" for c in calls)
    assert any(c[0] == "sub" and c[1][0] == "hermes" for c in calls)


def test_install_opencode_branch(monkeypatch, tmp_path):
    cfg_path = tmp_path / "opencode" / "opencode.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    target_pkg = str(tmp_path / "integrations" / "opencode")
    cfg_path.write_text(json.dumps({"plugins": [{"package": target_pkg}, {"package": "other"}]}))
    monkeypatch.setattr(setup_token_mod, "main", lambda: None)
    monkeypatch.setattr(install_mod.paths, "token_file", lambda: tmp_path / "token")
    (tmp_path / "token").write_text("token-value\n")
    monkeypatch.setattr(install_mod.paths, "opencode_config", lambda: cfg_path)
    monkeypatch.setattr(install_mod, "ROOT", tmp_path)
    install_mod.main(["--opencode"])
    cfg = json.loads(cfg_path.read_text())
    assert cfg["providers"]["jev-auto"]["name"] == "Jev Auto"
    assert cfg["plugins"] == [{"package": "other"}]


def test_install_both_flags(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(setup_token_mod, "main", lambda: calls.append("token"))
    monkeypatch.setattr(install_mod.paths, "token_file", lambda: tmp_path / "token")
    monkeypatch.setattr(install_mod.shutil, "copy2", lambda src, dst: calls.append(("copy", str(src))))
    monkeypatch.setattr(install_mod.subprocess, "run", lambda cmd, **kw: calls.append(("sub", list(cmd))))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes"))
    cfg_path = tmp_path / "opencode" / "opencode.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text("{}")
    monkeypatch.setattr(install_mod.paths, "opencode_config", lambda: cfg_path)
    monkeypatch.setattr(install_mod, "ROOT", tmp_path)
    install_mod.main(["--hermes", "--opencode"])
    assert calls.count("token") == 1


# --------------------------------------------------------------------------- #
# ledger


class _FakeCursor:
    def __init__(self, rows=None):
        self._rows = rows or []

    def __iter__(self):
        return iter(self._rows)

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _FakeDB:
    def __init__(self, raise_alter=False):
        self.raise_alter = raise_alter
        self.committed = False

    def executescript(self, sql):
        pass

    def execute(self, sql, params=()):
        if "PRAGMA table_info" in sql:
            return _FakeCursor([])
        if "ALTER TABLE" in sql and self.raise_alter:
            raise sqlite3.OperationalError("cannot add column")
        return _FakeCursor([])

    def commit(self):
        self.committed = True

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_ledger_connect_migration_fails_raises(monkeypatch, tmp_path):
    """PRAGMA reports no columns, ALTER fails -> line 49 raise."""
    monkeypatch.setattr(
        ledger_mod.paths, "ledger_file", lambda: tmp_path / "ledger_a.sqlite3"
    )
    db_path = tmp_path / "ledger_a.sqlite3"
    db_path.touch()
    fake = _FakeDB(raise_alter=True)
    monkeypatch.setattr(ledger_mod.sqlite3, "connect", lambda path, **kw: fake)
    with pytest.raises(sqlite3.OperationalError):
        ledger_mod.connect()


def test_ledger_connect_additive_migration_recheck(monkeypatch, tmp_path):
    """ALTER fails but re-query shows the column present -> skip raise (48->42)."""
    monkeypatch.setattr(
        ledger_mod.paths, "ledger_file", lambda: tmp_path / "ledger_b.sqlite3"
    )
    (tmp_path / "ledger_b.sqlite3").touch()
    seen = set()

    def pragma(sql):
        return _FakeCursor([(0, c, "TEXT", 0, None, 0) for c in seen])

    def execute(sql, params=()):
        if "PRAGMA table_info" in sql:
            return pragma(sql)
        if "ALTER TABLE" in sql:
            seen.add(sql.split("ADD COLUMN ")[-1].split()[0])
            raise sqlite3.OperationalError("cannot add column")
        return _FakeCursor([])

    fake = _FakeDB(raise_alter=False)
    fake.execute = execute
    monkeypatch.setattr(
        ledger_mod.paths, "ledger_file", lambda: tmp_path / "ledger_b.sqlite3"
    )
    monkeypatch.setattr(ledger_mod.sqlite3, "connect", lambda path, **kw: fake)
    db = ledger_mod.connect()
    assert db is fake


def test_ledger_record_and_snapshot(monkeypatch, tmp_path):
    db_path = tmp_path / "ledger.sqlite3"
    monkeypatch.setattr(ledger_mod.paths, "ledger_file", lambda: db_path)
    ledger_mod.connect()  # create schema + add columns (covers 36-45)
    ledger_mod.record(
        "s1", "inference", "openrouter", "m1", "coding", "complete",
        usage={"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.001},
        turn_id="t1",
    )
    # Negative cost is clamped to None (line 64).
    ledger_mod.record("s2", "inference", "openrouter", "m2", "coding", "complete",
                      usage={"cost": -3})
    ledger_mod.record("s1", "decision", "openrouter", "m1", "coding", "complete")
    rows = ledger_mod.usage_rows(0)  # covers 76-81 (two inference-complete rows)
    assert len(rows) == 2
    snap = ledger_mod.snapshot()  # covers 84-110
    assert snap["totals"]["events"] == 3
    assert snap["latest_success"] is not None


# --------------------------------------------------------------------------- #
# matrix_refresh


def _stale_matrix(monkeypatch, tmp_path):
    monkeypatch.setattr(
        matrix_refresh_mod.paths, "ensure_var_dir",
        lambda: tmp_path / "var",
    )
    (tmp_path / "var").mkdir(parents=True, exist_ok=True)
    # no stamp file -> matrix is stale
    matrix_refresh_mod._thread = None
    matrix_refresh_mod._last_attempt = 0.0


def test_matrix_needs_refresh_disabled():
    assert matrix_refresh_mod.needs_refresh({"matrix_refresh": {"max_age_seconds": 0}}) is False


def test_matrix_maybe_refresh_runs_build(monkeypatch, tmp_path):
    _stale_matrix(monkeypatch, tmp_path)
    started = []
    matrix_refresh_mod.maybe_refresh(build_fn=lambda: started.append("built"))
    # build runs in a daemon thread; give it a moment
    threading.Event().wait(0.2)
    assert started == ["built"]


def test_matrix_maybe_refresh_already_running(monkeypatch, tmp_path):
    _stale_matrix(monkeypatch, tmp_path)
    blocker = threading.Event()
    matrix_refresh_mod.maybe_refresh(build_fn=blocker.wait)
    threading.Event().wait(0.2)
    # bypass the failure cooldown so the thread-alive branch is reached
    matrix_refresh_mod._last_attempt = 0.0
    assert matrix_refresh_mod.maybe_refresh() is True  # line 101-102
    blocker.set()


def test_matrix_maybe_refresh_exception(monkeypatch, tmp_path):
    _stale_matrix(monkeypatch, tmp_path)
    monkeypatch.setattr(matrix_refresh_mod, "needs_refresh", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert matrix_refresh_mod.maybe_refresh() is False  # line 109-110


def test_matrix_default_build_missing_spec(monkeypatch):
    monkeypatch.setattr(
        "importlib.util.spec_from_file_location", lambda *a, **k: None
    )
    with pytest.raises(RuntimeError, match="not found in this install"):  # line 119
        matrix_refresh_mod._default_build()


def test_matrix_run_build_success_and_failure(monkeypatch, tmp_path):
    _stale_matrix(monkeypatch, tmp_path)
    # success -> record_build writes stamp
    matrix_refresh_mod._run_build(build_fn=lambda: None)
    assert matrix_refresh_mod.last_build_at() > 0
    # SystemExit swallowed
    matrix_refresh_mod._run_build(build_fn=lambda: (_ for _ in ()).throw(SystemExit(1)))
    # generic exception swallowed
    matrix_refresh_mod._run_build(build_fn=lambda: (_ for _ in ()).throw(ValueError("x")))


# --------------------------------------------------------------------------- #
# go_subscription


class _FakeResponse:
    def __init__(self, payload, code=200, raise_http=None):
        self._payload = payload
        self.code = code
        self.raise_http = raise_http

    def __enter__(self):
        if self.raise_http:
            import urllib.error

            raise urllib.error.HTTPError("url", self.code, "msg", {}, None)
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps(self._payload).encode()


class _FakeOpener:
    def __init__(self, response):
        self.response = response

    def open(self, req, timeout=None):
        return self.response


def test_go_error_instantiation():
    err = GoSubscriptionError("boom", 429)
    assert str(err) == "boom"
    assert err.status_code == 429


def test_go_request_with_body_and_json(monkeypatch):
    resp = _FakeResponse({"usage": {"rolling": {"percent": 10}}})
    monkeypatch.setattr(go_mod.urllib.request, "build_opener", lambda *a: _FakeOpener(resp))
    data = go_mod._request(go_mod.USAGE_URL, "key", {"messages": [{"role": "user", "content": "hi"}]})
    assert data == {"usage": {"rolling": {"percent": 10}}}


def test_go_request_http_error(monkeypatch):
    resp = _FakeResponse({}, raise_http=True)
    monkeypatch.setattr(go_mod.urllib.request, "build_opener", lambda *a: _FakeOpener(resp))
    with pytest.raises(GoSubscriptionError, match="HTTP"):
        go_mod._request(go_mod.USAGE_URL, "key")


def test_go_request_oserror(monkeypatch):
    class _BadOpener:
        def open(self, req, timeout=None):
            raise OSError("down")
    monkeypatch.setattr(go_mod.urllib.request, "build_opener", lambda *a: _BadOpener())
    with pytest.raises(GoSubscriptionError, match="transport"):
        go_mod._request(go_mod.USAGE_URL, "key")


def test_go_request_non_dict(monkeypatch):
    resp = _FakeResponse(["not", "a", "dict"])
    monkeypatch.setattr(go_mod.urllib.request, "build_opener", lambda *a: _FakeOpener(resp))
    with pytest.raises(GoSubscriptionError, match="Invalid Go response"):
        go_mod._request(go_mod.USAGE_URL, "key")


def test_go_complete_no_key(monkeypatch):
    monkeypatch.setattr(go_mod, "read_go_key", lambda: "")
    with pytest.raises(GoSubscriptionError, match="No provider-scoped"):
        go_mod.complete({"messages": []}, "opencode-go/m1")


def test_go_complete_bad_model(monkeypatch):
    monkeypatch.setattr(go_mod, "read_go_key", lambda: "k")
    monkeypatch.setattr(go_mod, "_request", lambda url, key, body=None: {"usage": {
        "rolling": {"status": "ok", "percent": 10},
        "weekly": {"status": "ok", "percent": 10},
        "monthly": {"status": "ok", "percent": 10},
    }})
    with pytest.raises(GoSubscriptionError, match="Go model ID"):
        go_mod.complete({"messages": []}, "")


def test_go_complete_invalid_choices(monkeypatch):
    monkeypatch.setattr(go_mod, "read_go_key", lambda: "k")
    monkeypatch.setattr(
        go_mod, "_request",
        lambda url, key, body=None: {"usage": {
            "rolling": {"status": "ok", "percent": 10},
            "weekly": {"status": "ok", "percent": 10},
            "monthly": {"status": "ok", "percent": 10},
        }}
        if url == go_mod.USAGE_URL else {"choices": []},
    )
    with pytest.raises(GoSubscriptionError, match="Invalid OpenAI Go completion"):
        go_mod.complete({"messages": []}, "m1")


def test_go_read_key_env(monkeypatch):
    monkeypatch.setenv("OPENCODE_GO_API_KEY", "env-key")
    assert go_mod.read_go_key() == "env-key"


def test_go_read_key_from_file(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    monkeypatch.setattr(go_mod.paths, "HOME", tmp_path)
    auth_dir = tmp_path / ".local" / "share" / "opencode"
    auth_dir.mkdir(parents=True, exist_ok=True)
    (auth_dir / "auth.json").write_text(
        json.dumps({"opencode-go": {"type": "api", "key": "file-key"}})
    )
    assert go_mod.read_go_key() == "file-key"


def test_go_read_key_none_when_missing(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    monkeypatch.setattr(go_mod.paths, "HOME", tmp_path)
    assert go_mod.read_go_key() is None


def test_go_noreturn_redirect_handler_returns_none():
    assert go_mod._NoRedirect().redirect_request(
        None, None, 301, "moved", {}, "http://x/"
    ) is None


def test_go_read_key_invalid_api_key_returns_none(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENCODE_GO_API_KEY", raising=False)
    monkeypatch.setattr(go_mod.paths, "HOME", tmp_path)
    auth_dir = tmp_path / ".local" / "share" / "opencode"
    auth_dir.mkdir(parents=True, exist_ok=True)
    (auth_dir / "auth.json").write_text(
        json.dumps({"opencode-go": {"type": "api", "key": ""}})
    )
    assert go_mod.read_go_key() is None


def test_matrix_default_build_success_path(monkeypatch):
    spec = mock.MagicMock()
    spec.loader = mock.MagicMock()
    module = mock.MagicMock()
    monkeypatch.setattr("importlib.util.spec_from_file_location", lambda *a, **k: spec)
    monkeypatch.setattr("importlib.util.module_from_spec", lambda s: module)
    matrix_refresh_mod._default_build()
    module.build.assert_called_once_with(probe_live=False)

