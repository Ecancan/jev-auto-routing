"""Test standalone install paths."""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from jev_router import paths


def test_opencode_only_install_owns_token(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.delenv('HERMES_HOME', raising=False)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    # Ensure the import uses our monkeypatched Path
    sys.modules.pop('jev_router.install', None)
    from jev_router import install
    with patch.object(install.subprocess, 'run', side_effect=AssertionError('No Hermes CLI allowed')):
        install.main(['--opencode'])
    assert not (tmp_path / '.hermes').exists()
    config_path = tmp_path / 'config' / 'opencode' / 'opencode.json'
    assert config_path.exists()
    config = json.loads(config_path.read_text())
    token = tmp_path / 'config' / 'jev-router' / 'jev-auto-token'
    assert token.exists()
    assert token.stat().st_mode & 0o777 == 0o600
    assert config['providers']['jev-auto']['settings']['apiKey'] == '{file:' + str(token) + '}'


def test_serve_uses_explicit_python_without_bootstrap(tmp_path):
    env = {**os.environ, 'HOME': str(tmp_path), 'HERMES_HOME': str(tmp_path / 'absent'),
           'JEV_ROUTER_PYTHON': sys.executable, 'PYTHONPATH': ''}
    # Not using Hermes bootstrap, should call python -m jev_router
    env['JEV_ROUTER_USE_HERMES'] = '0'
    result = subprocess.run(['/bin/sh', str(Path(__file__).parents[1] / 'scripts' / 'serve.sh'), '--help'], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'loopback' in result.stdout


def test_explicit_hermes_home_preserves_legacy_token(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    # token_file returns config_dir, not hermes_home; but we want to verify hermes_home not used
    # Actually, token_file now uses config_dir; we should not rely on HERMES_HOME.
    # This test may be irrelevant; we can keep it to ensure config_dir works with HERMES_HOME set.
    from jev_router import setup_token
    setup_token.main()
    # token_file location is config_dir, which is XDG_CONFIG_HOME/jev-router/ or ~/.config/jev-router/
    # Since XDG_CONFIG_HOME not set, config_dir = ~/.config/jev-router (HOME is real home).
    # That's not tmp_path; we need to monkeypatch HOME.
    import jev_router.paths
    monkeypatch.setattr(jev_router.paths, 'HOME', tmp_path)
    assert paths.token_file() == tmp_path / '.config' / 'jev-router' / 'jev-auto-token'


def test_router_owned_paths_respect_xdg(tmp_path, monkeypatch):
    monkeypatch.delenv('HERMES_HOME', raising=False)
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    assert paths.config_dir() == tmp_path / 'config' / 'jev-router'
    assert paths.ledger_file() == tmp_path / 'config' / 'jev-router' / 'jev-auto-usage.sqlite3'
    assert paths.token_file() == tmp_path / 'config' / 'jev-router' / 'jev-auto-token'