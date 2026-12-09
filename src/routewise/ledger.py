"""Local-only, prompt-free usage ledger for the Auto provider."""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import time

from . import paths

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL,
  session TEXT NOT NULL,
  kind TEXT NOT NULL,         -- always 'decision' or 'inference' (proxy.py call
                              -- sites only); not DB-enforced, mirrored narrowly
                              -- as a union in dashboard/src/api/types.ts.
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  workload TEXT NOT NULL,
  status TEXT NOT NULL,
  reason TEXT DEFAULT '',
  model_reason TEXT DEFAULT '',
  route TEXT DEFAULT '',
  input_tokens INTEGER,
  output_tokens INTEGER,
  cost_usd REAL,
  cost_basis TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
"""


def connect():
    path = paths.ledger_file()
    db = sqlite3.connect(path, timeout=10)
    os.chmod(path, 0o600)
    db.executescript(SCHEMA)
    columns = {row[1] for row in db.execute("PRAGMA table_info(events)")}
    for name in ('reason', 'model_reason', 'route', 'turn_id'):
        if name not in columns:
            try:
                db.execute('ALTER TABLE events ADD COLUMN ' + name + " TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                # Another request may have completed this additive migration.
                if name not in {row[1] for row in db.execute("PRAGMA table_info(events)")}:
                    raise
    db.commit()
    return db


def record(session, kind, provider, model, workload, status, reason='', model_reason='', route='', usage=None, cost_basis="unreported", turn_id=''):
    # Preserve original positional (..., status, usage, cost_basis) API.
    if isinstance(reason, dict) or reason is None:
        usage, cost_basis = reason, model_reason or cost_basis
        reason, model_reason = '', ''
    usage = usage if isinstance(usage, dict) else {}
    cost = usage.get("cost")
    if cost is not None:
        cost = float(cost)
        if cost < 0:
            cost = None
    input_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
    output_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
    turn_id = turn_id or ''
    with closing(connect()) as db, db:
        db.execute("""INSERT INTO events (ts, session, kind, provider, model, workload, status, reason, model_reason, route,
                       input_tokens, output_tokens, cost_usd, cost_basis, turn_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (int(time.time()), session[:200], kind, provider, model, workload, status, reason[:200], model_reason[:200], route[:200],
                    input_tokens, output_tokens, cost, cost_basis, turn_id[:200]))


def usage_rows(since_ts):
    """(ts, provider, model, input_tokens, output_tokens) for completed inference since since_ts."""
    with closing(connect()) as db:
        return db.execute("""SELECT ts, provider, model, input_tokens, output_tokens FROM events
                             WHERE kind='inference' AND status='complete' AND ts>=?""",
                          (int(since_ts),)).fetchall()


def snapshot():
    with closing(connect()) as db, db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""SELECT COUNT(*) AS events,
                           SUM(CASE WHEN kind='inference' THEN 1 ELSE 0 END) AS calls,
                           SUM(CASE WHEN kind='decision' THEN 1 ELSE 0 END) AS decisions,
                           COALESCE(SUM(cost_usd),0) AS known_cost,
                           SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) AS unknown_cost,
                           COALESCE(SUM(input_tokens),0) AS input_tokens,
                           COALESCE(SUM(output_tokens),0) AS output_tokens FROM events""").fetchone()
        models = db.execute("""SELECT provider, model, kind, COUNT(*) AS calls,
                              COALESCE(SUM(cost_usd),0) AS known_cost,
                              SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) AS unknown_cost
                              FROM events GROUP BY provider, model, kind ORDER BY known_cost DESC, calls DESC""").fetchall()
        daily = db.execute("""SELECT date(ts,'unixepoch','localtime') AS day,
                             COUNT(*) AS events, COALESCE(SUM(cost_usd),0) AS known_cost
                             FROM events WHERE ts>=? GROUP BY day ORDER BY day""",
                           (int(time.time()) - 30*86400,)).fetchall()
        success = db.execute("SELECT ts,provider,model FROM events WHERE kind='inference' AND status='complete' ORDER BY id DESC LIMIT 1").fetchone()
        recent = db.execute("""SELECT ts, session, kind, provider, model, workload, status,
                              reason, model_reason, route, input_tokens, output_tokens, cost_usd, cost_basis
                              FROM events ORDER BY id DESC LIMIT 100""").fetchall()
    recent = [dict(row) for row in recent]
    for row in recent:
        row['access_mode'] = 'subscription' if row['provider'] in ('openai-codex', 'anthropic', 'opencode-console', 'opencode-go', 'claude-code') else 'api' if row['provider'] == 'openrouter' else 'unknown'
    return {"latest_success": dict(success) if success else None, "totals": dict(rows), "models": [dict(row) for row in models],
            "daily": [dict(row) for row in daily], "recent": recent}


def usage_report(hours=24, by="provider", limit=8):
    """Windowed, read-only usage summary for status commands (no prompt data).

    ``by`` is ``provider`` or ``model``. Counts cover only ledger events; a
    missing ledger yields ``available: False`` rather than fabricated zeros."""
    hours = max(1, min(int(hours), 24 * 90))
    by_model = by == "model"
    path = paths.ledger_file()
    if not path.exists():
        return {"available": False, "hours": hours, "by": "model" if by_model else "provider"}
    since = int(time.time()) - hours * 3600
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)) as db:
        last = db.execute("SELECT ts, provider, model FROM events WHERE kind='inference' "
                          "AND status='complete' ORDER BY id DESC LIMIT 1").fetchone()
        decisions = db.execute("SELECT COUNT(*) FROM events WHERE kind='decision' AND ts>=?", (since,)).fetchone()[0]
        group = "provider, model" if by_model else "provider, ''"
        rows = db.execute(f"""SELECT {group}, COUNT(*), SUM(status='complete'), SUM(status!='complete'),
                              COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0),
                              COALESCE(SUM(cost_usd),0)
                              FROM events WHERE kind='inference' AND ts>=?
                              GROUP BY 1, 2 ORDER BY 3 DESC LIMIT ?""",
                           (since, int(limit) if by_model else 100)).fetchall()
    return {"available": True, "hours": hours, "by": "model" if by_model else "provider",
            "decisions": decisions,
            "last_success": {"ts": last[0], "provider": last[1], "model": last[2]} if last else None,
            "rows": [{"provider": r[0], "model": r[1] or None, "calls": r[2], "ok": r[3] or 0, "errors": r[4] or 0,
                      "input_tokens": r[5], "output_tokens": r[6], "cost_usd": round(r[7], 6)} for r in rows]}
