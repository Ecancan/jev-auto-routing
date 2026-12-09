"""Unified command line: ``routewise [serve|route|install|matrix]``.

Serving is the default so the existing supervisors (LaunchAgent, systemd,
``scripts/serve.sh``) keep working unchanged.
"""
from __future__ import annotations

import argparse
import sys


def _serve(argv):
    from . import proxy
    return proxy.main(argv)


def _route(argv):
    from . import router
    return router.main(argv)


def _install(argv):
    from . import install
    return install.main(argv)


def _dashboard_user(argv):
    from . import dashboard_users
    return dashboard_users.cli(argv)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    commands = {
        "serve": ("Run the loopback provider (default)", _serve),
        "route": ("Route one turn via Jev", _route),
        "install": ("Register the provider with Hermes and/or OpenCode", _install),
        "dashboard-user": ("List dashboard accounts or set a password", _dashboard_user),
    }
    # Backwards compatibility: bare arguments belong to ``serve`` unless a
    # known subcommand or one of route's required flags is present.
    name, rest = "serve", argv
    if argv and argv[0] in commands:
        name, rest = argv[0], argv[1:]
    elif any(a in ("--session", "--prompt-file", "--harness", "--run", "--decision-only") for a in argv):
        name, rest = "route", argv
    elif any(a in ("--hermes", "--opencode") for a in argv):
        name, rest = "install", argv

    if name == "serve" and rest and rest[0] in ("-h", "--help"):
        parser = argparse.ArgumentParser(
            prog="routewise",
            description="Routewise — loopback OpenAI-compatible router",
        )
        sub = parser.add_subparsers(dest="command", metavar="{serve,route,install,dashboard-user}")
        for key, (help_text, _) in commands.items():
            sub.add_parser(key, help=help_text, add_help=False)
        parser.print_help()
        return 0
    return commands[name][1](rest)


if __name__ == "__main__":
    sys.exit(main())
