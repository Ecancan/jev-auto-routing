"""Setup token with explicit XDG_CONFIG_HOME handling, no hermes_home dependency."""
import os
import secrets
from pathlib import Path

from routewise import paths


def main():
    env_file = paths.hermes_env_file()
    token_file = paths.token_file()
    parent = env_file.parent
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    old = env_file.read_text() if env_file.exists() else ""
    def value(prefix):
        return next((line.partition("=")[2].strip().strip("\"'") for line in old.splitlines()
                     if line.startswith(prefix)), "")
    existing = value("ROUTEWISE_API_KEY=")
    legacy = value("JEV_AUTO_API_KEY=")          # pre-rename install: keep the same token
    if existing or legacy:
        token = existing or legacy
    elif token_file.exists():
        token = token_file.read_text().strip()
    else:
        token = secrets.token_urlsafe(36)
    if not existing:
        with os.fdopen(os.open(env_file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as handle:
            handle.write(("" if not old or old.endswith("\n") else "\n") + "ROUTEWISE_API_KEY=" + token + "\n")
    if not token_file.exists():
        token_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            handle.write(token + "\n")
    else:
        if token_file.read_text().strip() != token:
            raise RuntimeError("Proxy token mismatch between config env and token file")
    os.chmod(token_file, 0o600)
    print("Local token installed; value withheld")

if __name__ == "__main__":
    main()
