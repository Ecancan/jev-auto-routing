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


# Who sent the request (see clients.py). Added additively; old rows read as ''.
CLIENT_COLUMNS = ('client_machine', 'client_os', 'client_harness', 'client_version', 'client_address')


def connect():
    path = paths.ledger_file()
    db = sqlite3.connect(path, timeout=10)
    os.chmod(path, 0o600)
    db.executescript(SCHEMA)
    columns = {row[1] for row in db.execute("PRAGMA table_info(events)")}
    for name in ('reason', 'model_reason', 'route', 'turn_id') + CLIENT_COLUMNS:
        if name not in columns:
            try:
                db.execute('ALTER TABLE events ADD COLUMN ' + name + " TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                # Another request may have completed this additive migration.
                if name not in {row[1] for row in db.execute("PRAGMA table_info(events)")}:
                    raise
    # Live evaluation: why a call failed (quota/timeout/connection/...) and how long it took.
    # Reliability signals, kept apart from answer quality. Old rows read as ''/NULL.
    for name, decl in (('error_class', "TEXT DEFAULT ''"), ('latency_ms', 'INTEGER'), ('error_detail', "TEXT DEFAULT ''")):
        if name not in columns:
            try:
                db.execute('ALTER TABLE events ADD COLUMN ' + name + ' ' + decl)
            except sqlite3.OperationalError:
                if name not in {row[1] for row in db.execute("PRAGMA table_info(events)")}:
                    raise
    db.commit()
    return db


def record(session, kind, provider, model, workload, status, reason='', model_reason='', route='', usage=None, cost_basis="unreported", turn_id='', *, client=None,
           error_class='', latency_ms=None, error_detail=''):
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
    client = client or {}
    client_values = tuple(str(client.get(c[len('client_'):], '') or '')[:64] for c in CLIENT_COLUMNS)
    with closing(connect()) as db, db:
        db.execute("""INSERT INTO events (ts, session, kind, provider, model, workload, status, reason, model_reason, route,
                       input_tokens, output_tokens, cost_usd, cost_basis, turn_id,
                       client_machine, client_os, client_harness, client_version, client_address,
                       error_class, latency_ms, error_detail)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (int(time.time()), session[:200], kind, provider, model, workload, status, reason[:200], model_reason[:200], route[:200],
                    input_tokens, output_tokens, cost, cost_basis, turn_id[:200]) + client_values
                   + (str(error_class or '')[:40], None if latency_ms is None else max(0, int(latency_ms)),
                      str(error_detail or '')[:2000]))


SUBSCRIPTION_PROVIDERS = ('openai-codex', 'anthropic', 'opencode-console', 'opencode-go', 'claude-code')
EVENT_FIELDS = """id, ts, session, kind, provider, model, workload, status, reason, model_reason, route,
                  input_tokens, output_tokens, cost_usd, cost_basis,
                  client_machine, client_os, client_harness, client_version, client_address,
                  error_class, latency_ms, error_detail"""


def _event(row):
    out = dict(row)
    out['access_mode'] = ('subscription' if out['provider'] in SUBSCRIPTION_PROVIDERS
                          else 'api' if out['provider'] == 'openrouter' else 'unknown')
    for name in CLIENT_COLUMNS + ('error_class', 'error_detail'):
        out[name] = out.get(name) or ''
    return out


ACTIVITY_FILTERS = {'machine': 'client_machine', 'harness': 'client_harness', 'provider': 'provider',
                    'model': 'model', 'kind': 'kind'}


def activity(filters=None, limit=200, before_id=None, days=30):
    """Filtered event list plus facet counts for the Activity view (metadata only).

    ``filters`` maps machine/harness/provider/model/kind/status to an exact
    value; '' for machine or harness means "not recorded" (rows from before
    client tracking or from unidentified callers)."""
    filters = filters or {}
    limit = max(1, min(int(limit), 500))
    since = int(time.time()) - max(1, min(int(days), 365)) * 86400
    where, args = ['ts>=?'], [since]
    for key, column in ACTIVITY_FILTERS.items():
        if key in filters:
            where.append('COALESCE(%s, \'\')=?' % column)
            args.append(str(filters[key])[:200])
    status = filters.get('status')
    if status == 'complete':
        where.append("status='complete'")
    elif status == 'error':
        where.append("status!='complete'")
    clause = ' AND '.join(where)
    with closing(connect()) as db, db:
        db.row_factory = sqlite3.Row
        page_where = clause + (' AND id<?' if before_id else '')
        page_args = args + ([int(before_id)] if before_id else [])
        rows = db.execute("SELECT " + EVENT_FIELDS + " FROM events WHERE " + page_where + " ORDER BY id DESC LIMIT ?",
                          page_args + [limit + 1]).fetchall()
        total = db.execute("SELECT COUNT(*) FROM events WHERE " + clause, args).fetchone()[0]
        # Facets ignore their own filter so every option stays reachable.
        facets = {}
        for key, column in (('machine', 'client_machine'), ('harness', 'client_harness'), ('provider', 'provider')):
            f_where, f_args = ['ts>=?'], [since]
            for other, other_column in ACTIVITY_FILTERS.items():
                if other != key and other in filters:
                    f_where.append('COALESCE(%s, \'\')=?' % other_column)
                    f_args.append(str(filters[other])[:200])
            facets[key] = [{'value': r[0] or '', 'count': r[1]} for r in db.execute(
                "SELECT COALESCE(%s, ''), COUNT(*) FROM events WHERE %s GROUP BY 1 ORDER BY 2 DESC LIMIT 50"
                % (column, ' AND '.join(f_where)), f_args)]
        # The client summary ignores the machine/harness filter so the other clients stay selectable.
        c_where, c_args = ['ts>=?', "kind='inference'"], [since]  # type: list[str], list[object]
        for key in ('provider', 'model'):
            if key in filters:
                c_where.append('%s=?' % ACTIVITY_FILTERS[key])
                c_args.append(str(filters[key])[:200])
        if status == 'complete':
            c_where.append("status='complete'")
        elif status == 'error':
            c_where.append("status!='complete'")
        clients = db.execute("""SELECT COALESCE(client_machine,''), COALESCE(client_os,''), COALESCE(client_harness,''),
                                MAX(COALESCE(client_version,'')), provider, model,
                                COUNT(*), SUM(status='complete'), COALESCE(SUM(input_tokens),0) + COALESCE(SUM(output_tokens),0),
                                COALESCE(SUM(cost_usd),0), MAX(ts)
                                FROM events WHERE """ + ' AND '.join(c_where) + """
                                GROUP BY 1, 3, 5, 6 ORDER BY 7 DESC LIMIT 200""", c_args).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        'days': int(days), 'total': total, 'events': [_event(r) for r in rows],
        'next_before_id': rows[-1]['id'] if more and rows else None,
        'facets': facets,
        'clients': [{'machine': c[0], 'os': c[1], 'harness': c[2], 'version': c[3], 'provider': c[4], 'model': c[5],
                     'calls': c[6], 'ok': c[7] or 0, 'tokens': c[8], 'cost_usd': round(c[9], 6), 'last_ts': c[10]}
                    for c in clients],
    }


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
        recent = db.execute("SELECT " + EVENT_FIELDS + " FROM events ORDER BY id DESC LIMIT 100").fetchall()
    recent = [_event(row) for row in recent]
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
