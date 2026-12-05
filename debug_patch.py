"""Testing Path.home monkeypatch."""
import json
from pathlib import Path
from unittest.mock import patch

from jev_router import install
from jev_router import paths

import tempfile
tmp = tempfile.mkdtemp()
print('temp:', tmp)
print('Path.home() before patch:', Path.home())
Path.home = classmethod(lambda cls: Path(tmp))
print('Path.home() after patch:', Path.home())
print('install.Path.home:', install.Path.home)
print('Calling install.main with --opencode')
install.main(['--opencode'])
print('Exists .config/opencode/opencode.json?', (Path.home() / '.config' / 'opencode' / 'opencode.json').exists())