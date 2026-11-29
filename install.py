#!/usr/bin/env python3
"""Install Jev Auto into Hermes, OpenCode, or both without changing defaults."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
PORT = 8766


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--hermes", action="store_true")
    parser.add_argument("--opencode", action="store_true")
    args = parser.parse_args()
    if not args.hermes and not args.opencode:
        parser.error("Choose --hermes, --opencode, or both")
    home = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))
    subprocess.run([sys.executable, str(ROOT / "setup_token.py")], check=True)
    if args.hermes:
        dest = home / "plugins" / "model-providers" / "jev-auto"
        dest.mkdir(parents=True, exist_ok=True)
        for name in ("__init__.py", "plugin.yaml"):
            shutil.copy2(ROOT / "integrations" / "hermes" / "jev-auto" / name, dest / name)
        alias = {"provider": "jev-auto", "model": "auto",
                 "base_url": f"http://127.0.0.1:{PORT}/v1", "key_env": "JEV_AUTO_API_KEY"}
        subprocess.run(["hermes", "config", "set", "model.aliases.hermes-auto", json.dumps(alias)], check=True)
        print("Hermes: /model hermes-auto (default unchanged)")
    if args.opencode:
        path = Path.home() / ".config" / "opencode" / "opencode.json"
        cfg = json.loads(path.read_text()) if path.exists() else {}
        cfg.setdefault("providers", {})["jev-auto"] = {
            "name": "Jev Auto", "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"http://127.0.0.1:{PORT}/v1",
                         "apiKey": "{file:" + str(home / "jev-auto-token") + "}"},
            "models": {"auto": {"modelID": "auto", "name": "Auto",
                                "capabilities": {"tools": True, "input": ["text"], "output": ["text"]},
                                "limit": {"context": 100000, "output": 8192}}},
        }
        # An earlier auto-switching plugin fights the provider model and must
        # be disabled, but leave all unrelated plugins untouched.
        if isinstance(cfg.get("plugins"), list):
            cfg["plugins"] = [p for p in cfg["plugins"] if not (
                isinstance(p, dict) and p.get("package") == str(ROOT / "integrations" / "opencode"))]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
        print("OpenCode: jev-auto/auto (default unchanged)")
    print("Start the local server: " + str(ROOT / "serve.sh"))


if __name__ == "__main__":
    main()
