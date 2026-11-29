#!/usr/bin/env python3
"""Bounded live OpenRouter inference smoke test; never prints credentials."""
import argparse
import json
import os
import sys
from pathlib import Path
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from jev_router import paths  # noqa: E402


def key_from_hermes():
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if key:
        return key
    path = paths.hermes_env_file()
    if path.exists():
        for line in path.read_text().splitlines():
            if line.startswith("OPENROUTER_API_KEY="):
                return line.partition("=")[2].strip().strip('"').strip("'")
    raise SystemExit("OpenRouter key unavailable")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("model", choices=["deepseek/deepseek-v3.2", "anthropic/claude-opus-4.6"])
    args = parser.parse_args()
    request = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps({"model": args.model, "messages": [{"role": "user", "content": "Reply with exactly: ROUTER_INFERENCE_OK"}], "max_tokens": 32}).encode(),
        headers={"Authorization": "Bearer " + key_from_hermes(), "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=50) as response:
            result = json.load(response)
    except urllib.error.HTTPError as exc:
        raise SystemExit("OpenRouter HTTP " + str(exc.code))
    print(json.dumps({"model": result.get("model"), "reply": result["choices"][0]["message"].get("content"), "usage": result.get("usage")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
