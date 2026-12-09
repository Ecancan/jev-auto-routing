"""Pre-rename (Jev Auto) installs keep working after the Routewise rename."""
from routewise import paths, proxy


def test_new_env_wins_legacy_env_still_read(monkeypatch):
    monkeypatch.delenv("ROUTEWISE_VAR_DIR", raising=False)
    monkeypatch.setenv("JEV_ROUTER_VAR_DIR", "/legacy/var")
    assert str(paths.var_dir()) == "/legacy/var"
    monkeypatch.setenv("ROUTEWISE_VAR_DIR", "/new/var")
    assert str(paths.var_dir()) == "/new/var"
    monkeypatch.delenv("ROUTEWISE_GO_CONSOLE", raising=False)
    monkeypatch.setenv("JEV_GO_CONSOLE", "0")
    assert paths.env("ROUTEWISE_GO_CONSOLE", "1") == "0"
    assert paths.env("ROUTEWISE_NOT_SET_ANYWHERE", "d") == "d"


def test_legacy_state_files_used_only_when_new_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / "jev-auto-token").write_text("old")
    (tmp_path / "jev-auto-usage.sqlite3").write_text("")
    assert paths.token_file().name == "jev-auto-token"
    assert paths.ledger_file().name == "jev-auto-usage.sqlite3"
    (tmp_path / "routewise-token").write_text("new")
    assert paths.token_file().name == "routewise-token"


def test_legacy_config_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert paths.config_dir().name == "routewise"
    (tmp_path / "jev-router").mkdir()
    assert paths.config_dir().name == "jev-router"
    (tmp_path / "routewise").mkdir()
    assert paths.config_dir().name == "routewise"


def test_legacy_session_header_accepted():
    body = {"messages": [{"role": "user", "content": "hi"}]}
    assert proxy.session_key(body, {"X-Jev-Session": "abc"}) == proxy.session_key(body, {"X-Routewise-Session": "abc"})
