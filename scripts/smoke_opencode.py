#!/usr/bin/env python3
"""Test OpenCode with a temporary OpenRouter credential in the child environment."""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from smoke_inference import key_from_hermes


def main():
    isolated_plugin_test = "--plugin" in sys.argv
    env = dict(os.environ, OPENROUTER_API_KEY=key_from_hermes())
    model = "opencode/beam-free" if isolated_plugin_test else "openrouter/deepseek/deepseek-v3.2"
    cwd = str(Path.home() / ".hermes/cache/scratch/jev-router-opencode-test") if isolated_plugin_test else None
    args = ["opencode", "run", "--standalone"]
    if not isolated_plugin_test:
        args.extend(["--model", model])
    args.append("Reply with exactly: OPENCODE_ROUTER_OK")
    if isolated_plugin_test:
        args.extend(["--print-logs", "--log-level", "debug"])
    result = subprocess.run(
        args,
        env=env,
        cwd=cwd,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
        check=False,
    )
    if isolated_plugin_test:
        logfile = Path.home() / ".hermes/cache/scratch/jev-router-opencode.log"
        logfile.write_text(result.stderr)
        logfile.chmod(0o600)
        print("logfile:", logfile)
    print("exit:", result.returncode)
    print("reply:", result.stdout[-1000:])
    print("errors:", "\n".join(line[-400:] for line in result.stderr.splitlines() if any(term in line.lower() for term in ("jev-router", "plugin", "switchmodel", "error")))[-1600:])
    if result.returncode or "OPENCODE_ROUTER_OK" not in result.stdout:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
