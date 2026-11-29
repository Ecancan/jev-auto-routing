#!/usr/bin/env python3
"""RETIRED (still runnable). Jev-routed Hermes CLI loop; superseded by `jev-router route`."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from jev_router import router  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description="Jev routing for Hermes CLI turns")
    parser.add_argument("-q", "--query", help="Send one prompt; omit for a simple interactive loop")
    parser.add_argument("--session", default="jev-auto", help="Named Hermes conversation (default: jev-auto)")
    parser.add_argument("--decision-only", action="store_true", help="Print route without calling a model")
    args = parser.parse_args(argv)

    def dispatch(prompt):
        return router.main([prompt, "--session", args.session, "--harness", "hermes"] + ([] if args.decision_only else ["--run"]))

    if args.query is not None:
        return dispatch(args.query)
    if not sys.stdin.isatty():
        parser.error("Provide -q/--query in noninteractive mode")
    print(f"Jev → Hermes · session: {args.session} · exit: /exit")
    try:
        while True:
            prompt = input("hermes-auto> ").strip()
            if prompt in ("/exit", "/quit"):
                break
            if prompt:
                code = dispatch(prompt)
                if code:
                    print(f"Hermes exited with status {code}", file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
