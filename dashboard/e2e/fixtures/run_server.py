#!/usr/bin/env python3
"""Seed a throwaway router config + synthetic ledger, then serve it.

Must be launched with HERMES_HOME and ROUTEWISE_VAR_DIR already pointed at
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
    var_dir = os.environ.get("ROUTEWISE_VAR_DIR", "")
    if not home or not var_dir:
        raise SystemExit("refusing to run without an isolated HERMES_HOME/ROUTEWISE_VAR_DIR")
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

    from routewise import ledger, paths, proxy, setup_token
    from routewise.evolution import store as evolution_store

    setup_token.main()
    seed_config(paths)
    seed_ledger(ledger, paths)
    seed_evolution_outcomes(evolution_store)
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
    # Fabricated machines/harnesses: (machine, os, harness, version, address).
    clients = [
        ("studio-mac", "macOS", "hermes", "0.23.1", "100.64.0.10"),
        ("studio-mac", "macOS", "opencode", "2.4.2", "100.64.0.10"),
        ("build-box", "linux", "hermes", "0.23.0", "100.64.0.11"),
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
            client = random.Random(ts + 3).choice(clients)
            rows.append((ts, f"e2e-{day_offset}-{i}", "inference", provider, model, "general", "complete",
                         "jev", "catalog_choice", route, input_tokens, output_tokens, cost,
                         "reported" if cost is not None else "unreported") + client)
            rows.append((ts - 5, f"e2e-{day_offset}-{i}", "decision", "openrouter", "typesafe/jev-1.13",
                         "routing", "complete", "same_task", "", route, 120, 40, 0.0004, "reported") + client)
    rows.sort(key=lambda row: row[0])  # ids follow time, like a real ledger
    with closing(ledger.connect()) as db, db:
        db.executemany(
            """INSERT INTO events (ts, session, kind, provider, model, workload, status, reason, model_reason,
                                     route, input_tokens, output_tokens, cost_usd, cost_basis,
                                     client_machine, client_os, client_harness, client_version, client_address)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
    # One failed worker call (newest row) so the Activity error-details modal has data.
    ledger.record("e2e-error", "inference", "claude-code", "claude-sonnet-5-5", "coding", "error", "jev", "jev_model",
                  "subscription", None, "subscription",
                  client={"machine": "studio-mac", "os": "macOS", "harness": "hermes", "version": "0.23.1"},
                  error_class="quota", latency_ms=1834,
                  error_detail="ClaudeWorkerError (HTTP 429): claude worker failed (status 429, exit 1); "
                               "error: E2E fixture usage limit reached -> failed over to opencode-go/kimi-k3.1-pro")


def seed_evolution_outcomes(evolution_store):
    """Synthetic Model Evolution outcome rows for the gate-5 fixture shape
    (75% first-pass rate, 40% coverage, +25pp delta vs. the prior window),
    scaled up by 3x from the plan's canonical A=3,R=1,unknown=6 numbers so
    both windows clear the dashboard's real default min_sample=10 (the
    ratios -- and so the displayed rate/coverage/delta -- are identical).
    Plus one model/workload with only 'unknown' outcomes, to render the
    null-rate ('no verdicts yet') / null-delta ('insufficient data') row.
    Every id, provider and model name here is fabricated for this fixture;
    no real session, transcript or ledger content is read or written."""
    day = 86400
    now = int(time.time())
    window_end = (now // day) * day
    window_start = window_end - 7 * day
    prior_start = window_start - 7 * day
    cur_ts = window_end - 100
    prior_ts = window_start - 100
    null_ts = window_end - 50

    rows = []
    for i in range(9):
        rows.append(("e2e-evo-cur-acc-%d" % i, "openrouter", "deepseek/deepseek-v3.2", "coding",
                     "accepted", False, "explicit_unambiguous_endorsement", cur_ts))
    for i in range(3):
        rows.append(("e2e-evo-cur-rej-%d" % i, "openrouter", "deepseek/deepseek-v3.2", "coding",
                     "rejected_rework", False, "explicit_correction_requested", cur_ts))
    for i in range(18):
        rows.append(("e2e-evo-cur-unk-%d" % i, "openrouter", "deepseek/deepseek-v3.2", "coding",
                     "unknown", False, "no_unambiguous_signal", cur_ts))
    for i in range(6):
        rows.append(("e2e-evo-prior-acc-%d" % i, "openrouter", "deepseek/deepseek-v3.2", "coding",
                     "accepted", False, "explicit_unambiguous_endorsement", prior_ts))
    for i in range(6):
        rows.append(("e2e-evo-prior-rej-%d" % i, "openrouter", "deepseek/deepseek-v3.2", "coding",
                     "rejected_rework", False, "explicit_correction_requested", prior_ts))
    for i in range(5):
        rows.append(("e2e-evo-null-unk-%d" % i, "anthropic", "claude-sonnet-5-5", "general",
                     "unknown", False, "no_unambiguous_signal", null_ts))

    with closing(evolution_store.connect()) as db, db:
        for turn_id, provider, model, workload, label, positive_reasoning, reason_code, ts in rows:
            evolution_store.upsert_outcome(
                db, turn_id=turn_id, provider=provider, model=model, workload=workload, label=label,
                positive_reasoning=positive_reasoning, reason_code=reason_code,
                rubric_version="v1", answer_ts=ts,
            )
    # keep window_start/prior_start referenced for clarity of the fixture's shape
    assert window_start > prior_start


if __name__ == "__main__":
    main()
