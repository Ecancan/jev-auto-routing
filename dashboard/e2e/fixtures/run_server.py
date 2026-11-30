#!/usr/bin/env python3
"""Seed a throwaway router config + synthetic ledger, then serve it.

Must be launched with HERMES_HOME and JEV_ROUTER_VAR_DIR already pointed at
an isolated temp directory (see dashboard/e2e/fixtures/paths.ts /
playwright.config.ts). This script refuses to run without that, so an E2E
run can never seed data into, or serve, a real machine's state.

Invoked as a long-running process by Playwright's `webServer` option; it
blocks forever (ThreadingHTTPServer.serve_forever) and is killed by
Playwright when the test run ends.
"""
from contextlib import closing
import os
import random
import sys
import time


def main():
    home = os.environ.get("HERMES_HOME", "")
    var_dir = os.environ.get("JEV_ROUTER_VAR_DIR", "")
    if not home or not var_dir:
        raise SystemExit("refusing to run without an isolated HERMES_HOME/JEV_ROUTER_VAR_DIR")
    if home in ("/", str_home_default()) or var_dir in ("/",):
        raise SystemExit("refusing to run against what looks like a real home directory")

    # This script is the sole owner of the fixture directories' lifecycle: a
    # fresh wipe-and-recreate here, with nothing else (e.g. a Node-side
    # cleanup step) touching them concurrently, avoids a race where the
    # directory gets deleted out from under the server moments after it
    # finishes seeding.
    import shutil
    for path in (home, var_dir):
        shutil.rmtree(path, ignore_errors=True)

    from jev_router import ledger, paths, proxy, setup_token

    setup_token.main()
    seed_config(paths)
    seed_ledger(ledger, paths)
    proxy.main(["--port", os.environ.get("E2E_PORT", "18867")])


def str_home_default():
    from pathlib import Path
    return str(Path.home())


def seed_config(paths):
    paths.ensure_var_dir()
    routes_path = paths.routes_file()
    if not routes_path.exists():
        routes_path.write_text(paths.routes_example().read_text(encoding="utf-8"), encoding="utf-8")


def seed_ledger(ledger, paths):
    """Synthetic usage spread over the last 14 days so the overview chart,
    model breakdown and activity log all have something to render. No real
    prompts, accounts or costs; every value here is fabricated."""
    if paths.ledger_file().exists():
        return  # a previous run against this same fixture dir already seeded it
    now = int(time.time())
    providers = [
        ("openai-codex", "gpt-6.2-sol", "subscription"),
        ("openrouter", "deepseek/deepseek-v3.2", "budget"),
        ("anthropic", "claude-sonnet-5-5", "subscription"),
    ]
    rows = []
    for day_offset in range(14):
        day_ts = now - day_offset * 86400
        count = random.Random(day_offset).randint(2, 5)
        for i in range(count):
            provider, model, route = random.Random(day_offset * 10 + i).choice(providers)
            ts = day_ts - i * 600
            input_tokens = random.Random(ts).randint(200, 4000)
            output_tokens = random.Random(ts + 1).randint(100, 1500)
            cost = round(random.Random(ts + 2).uniform(0.001, 0.08), 5) if provider == "openrouter" else None
            rows.append((ts, f"e2e-{day_offset}-{i}", "inference", provider, model, "general", "complete",
                         "jev", "catalog_choice", route, input_tokens, output_tokens, cost,
                         "reported" if cost is not None else "unreported"))
            rows.append((ts - 5, f"e2e-{day_offset}-{i}", "decision", "openrouter", "typesafe/jev-1.13",
                         "routing", "complete", "same_task", "", route, 120, 40, 0.0004, "reported"))
    with closing(ledger.connect()) as db, db:
        db.executemany(
            """INSERT INTO events (ts, session, kind, provider, model, workload, status, reason, model_reason,
                                     route, input_tokens, output_tokens, cost_usd, cost_basis)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)


if __name__ == "__main__":
    main()
