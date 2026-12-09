"""Test standalone install paths."""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from routewise import paths


def test_opencode_only_install_owns_token(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.delenv('HERMES_HOME', raising=False)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    # Ensure the import uses our monkeypatched Path
    sys.modules.pop('routewise.install', None)
    from routewise import install
    with patch.object(install.subprocess, 'run', side_effect=AssertionError('No Hermes CLI allowed')):
        install.main(['--opencode'])
    assert not (tmp_path / '.hermes').exists()
    config_path = tmp_path / 'config' / 'opencode' / 'opencode.json'
    assert config_path.exists()
    config = json.loads(config_path.read_text())
    token = tmp_path / 'config' / 'routewise' / 'routewise-token'
    assert token.exists()
    assert token.stat().st_mode & 0o777 == 0o600
    assert config['providers']['routewise']['settings']['apiKey'] == '{file:' + str(token) + '}'


def test_serve_uses_explicit_python_without_bootstrap(tmp_path):
    env = {**os.environ, 'HOME': str(tmp_path), 'HERMES_HOME': str(tmp_path / 'absent'),
           'ROUTEWISE_PYTHON': sys.executable, 'PYTHONPATH': ''}
    # Not using Hermes bootstrap, should call python -m routewise
    env['ROUTEWISE_USE_HERMES'] = '0'
    result = subprocess.run(['/bin/sh', str(Path(__file__).parents[1] / 'scripts' / 'serve.sh'), '--help'], env=env,
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'loopback' in result.stdout


def test_explicit_hermes_home_preserves_legacy_token(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    assert paths.token_file() == tmp_path / 'routewise-token'
    assert paths.ledger_file() == tmp_path / 'routewise-usage.sqlite3'


def test_router_owned_paths_respect_xdg(tmp_path, monkeypatch):
    monkeypatch.delenv('HERMES_HOME', raising=False)
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    assert paths.config_dir() == tmp_path / 'config' / 'routewise'
    assert paths.ledger_file() == tmp_path / 'config' / 'routewise' / 'routewise-usage.sqlite3'
    assert paths.token_file() == tmp_path / 'config' / 'routewise' / 'routewise-token'