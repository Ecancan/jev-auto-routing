#!/usr/bin/env python3
"""Create one local proxy bearer token for Hermes and OpenCode; never print it."""
import os
import secrets

from . import paths


def main():
    home = paths.hermes_home()
    home.mkdir(parents=True, exist_ok=True)
    env = paths.hermes_env_file()
    token_file = paths.token_file()
    old = env.read_text() if env.exists() else ""
    existing = next((line.partition("=")[2].strip().strip("\"'") for line in old.splitlines()
                     if line.startswith("JEV_AUTO_API_KEY=")), "")
    if existing:
        token = existing
    elif token_file.exists():
        token = token_file.read_text().strip()
    else:
        token = secrets.token_urlsafe(36)
    if not existing:
        with os.fdopen(os.open(env, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as handle:
            handle.write(("" if not old or old.endswith("\n") else "\n") + "JEV_AUTO_API_KEY=" + token + "\n")
    if not token_file.exists():
        with os.fdopen(os.open(token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            handle.write(token + "\n")
    else:
        if token_file.read_text().strip() != token:
            raise RuntimeError("Proxy token mismatch between Hermes .env and token file")
    os.chmod(token_file, 0o600)
    print("Local token installed; value withheld")


if __name__ == "__main__":
    main()

