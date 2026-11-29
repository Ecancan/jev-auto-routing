#!/usr/bin/env python3
"""Start OpenCode with the existing Hermes OpenRouter key; never echo or copy it."""
import os
from pathlib import Path
import sys


def main():
    env = dict(os.environ)
    if not env.get("OPENROUTER_API_KEY"):
        home = Path(env.get("HERMES_HOME", str(Path.home() / ".hermes")))
        path = home / ".env"
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith("OPENROUTER_API_KEY="):
                    env["OPENROUTER_API_KEY"] = line.partition("=")[2].strip().strip('"').strip("'")
                    break
    if not env.get("OPENROUTER_API_KEY"):
        raise SystemExit("OpenRouter key not found in environment or Hermes .env")
    os.execvpe("opencode", ["opencode", *sys.argv[1:]], env)


if __name__ == "__main__":
    main()
