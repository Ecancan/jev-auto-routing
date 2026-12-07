"""Edge-case tests for the Codex subscription adapter."""
import pytest
import subprocess
from unittest.mock import Mock, patch
import io


def test_cli_not_found():
    from jev_router.codex_subscription import _ensure_codex_available
    with patch('shutil.which', return_value=None):
        with pytest.raises(RuntimeError, match='Codex CLI not found'):
            _ensure_codex_available()


def test_subprocess_file_not_found():
    from jev_router.codex_subscription import _Server
    with patch('subprocess.Popen', side_effect=FileNotFoundError('codex')):
        with pytest.raises(RuntimeError, match='Codex CLI not found'):
            _Server()


def test_raises_on_null_account():
    import jev_router.codex_subscription as cs
    from unittest.mock import Mock

    class MockServer:
        calls = []
        def request(self, method, params):
            if method == 'account/read':
                return {'account': None}
            return {}
        def wait_for(self, method): raise TimeoutError
        def close(self): pass

    with patch.object(cs, '_Server', Mock(return_value=MockServer())), patch('jev_router.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        with pytest.raises(RuntimeError, match='Not a ChatGPT subscription account'):
            cs.complete({'messages': [{'role': 'user', 'content': 'hi'}]}, 'test')


def test_raises_on_wrong_account_type():
    import jev_router.codex_subscription as cs

    class MockServer:
        def request(self, m, p):
            if m == 'account/read':
                return {'account': {'type': 'personal_access_token'}}
            return {}
        def wait_for(self, m): raise TimeoutError
        def close(self): pass

    with patch.object(cs, '_Server', Mock(return_value=MockServer())), patch('jev_router.codex_subscription.shutil.which', return_value='/usr/bin/codex'):
        with pytest.raises(RuntimeError, match='Not a ChatGPT subscription account'):
            cs.complete({'messages': []}, 'test')