"""Outcome storage for imported first-answer acceptance labels.

A NEW table (``outcomes``), separate from ``ledger.events`` -- per the plan,
historical import rows must never be added as new ``events``/kind rows. It
shares the same sqlite file as the ledger via ``ledger.connect()`` so the
existing ``HERMES_HOME`` wiring and 0600 permission enforcement apply
unchanged; this module never creates a second database file and never
touches the ``events`` table.

Stored fields are deliberately narrow: an opaque ``turn_id`` (stage 1's
linkage key), route metadata (provider/model/workload), the classifier's
label/reason_code/rubric_version, and timestamps. No transcript, prompt or
message text is ever written here -- callers must not pass any.
"""
from __future__ import annotations

from contextlib import closing
import re
import time

from .. import ledger

OUTCOMES_SCHEMA = """
CREATE TABLE IF NOT EXISTS outcomes (
  turn_id TEXT PRIMARY KEY,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  workload TEXT NOT NULL,
  label TEXT NOT NULL,
  positive_reasoning INTEGER NOT NULL DEFAULT 0,
  reason_code TEXT NOT NULL,
  rubric_version TEXT NOT NULL,
  answer_ts INTEGER NOT NULL,
  imported_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_outcomes_answer_ts ON outcomes(answer_ts);

CREATE TABLE IF NOT EXISTS outcomes_import_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- Live evaluation: one row per delivered turn, labeled from the user's next
-- message (implicit) or explicit feedback (/routewise good|bad). No message
-- text is stored; ``note`` is a short reason code at most.
CREATE TABLE IF NOT EXISTS turn_outcomes (
  turn_id TEXT PRIMARY KEY,
  session TEXT NOT NULL,
  task_id TEXT NOT NULL DEFAULT '',
  ts INTEGER NOT NULL,
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  model_norm TEXT NOT NULL DEFAULT '',
  workload TEXT NOT NULL DEFAULT '',
  label TEXT NOT NULL DEFAULT '',
  credit REAL NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT '',
  reason_code TEXT NOT NULL DEFAULT '',
  rubric_version TEXT NOT NULL DEFAULT '',
  positive_reasoning INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER,
  recorded_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_turn_outcomes_ts ON turn_outcomes(ts DESC);
CREATE INDEX IF NOT EXISTS idx_turn_outcomes_task ON turn_outcomes(task_id);

-- Task-level rollup for the "solved in one turn" metric.
CREATE TABLE IF NOT EXISTS task_outcomes (
  task_id TEXT PRIMARY KEY,
  session TEXT NOT NULL,
  first_turn_id TEXT NOT NULL DEFAULT '',
  first_model TEXT NOT NULL DEFAULT '',
  workload TEXT NOT NULL DEFAULT '',
  turns INTEGER NOT NULL DEFAULT 0,
  rejections INTEGER NOT NULL DEFAULT 0,
  resolved INTEGER NOT NULL DEFAULT 0,
  one_shot INTEGER NOT NULL DEFAULT 0,
  started_ts INTEGER NOT NULL,
  closed_ts INTEGER
);
CREATE INDEX IF NOT EXISTS idx_task_outcomes_started ON task_outcomes(started_ts DESC);

-- One row per session: the last delivered turn still awaiting a label.
-- Persisted so labeling survives proxy restarts.
CREATE TABLE IF NOT EXISTS session_last_turn (
  session TEXT PRIMARY KEY,
  task_id TEXT NOT NULL DEFAULT '',
  turn_id TEXT NOT NULL DEFAULT '',
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  workload TEXT NOT NULL DEFAULT '',
  latency_ms INTEGER,
  status TEXT NOT NULL DEFAULT 'pending',
  ts INTEGER NOT NULL
);
"""

# The classifier never produces this label; the importer assigns it itself,
# to the one synthetic (provider, model, workload) = ("unattributed", ...)
# bucket, for sessions whose first delivered answer could not be joined to
# exactly one completed ledger row. It is never guessed at per real model.
UNATTRIBUTED_LABEL = "unattributed"
UNATTRIBUTED_BUCKET = "unattributed"


def connect():
    """One sqlite3 connection with both ``events`` (ledger.py) and this
    module's additive tables migrated. Caller is responsible for commit via
    the ``with db:`` context-manager protocol, same as ``ledger.record``."""
    db = ledger.connect()
    db.executescript(OUTCOMES_SCHEMA)
    db.commit()
    return db


def upsert_outcome(db, *, turn_id, provider, model, workload, label,
                    positive_reasoning, reason_code, rubric_version, answer_ts):
    """Idempotent: re-importing the same turn_id overwrites its row in place,
    it never inserts a duplicate (turn_id is the primary key)."""
    db.execute(
        """INSERT INTO outcomes (turn_id, provider, model, workload, label, positive_reasoning,
                                  reason_code, rubric_version, answer_ts, imported_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(turn_id) DO UPDATE SET
             provider=excluded.provider, model=excluded.model, workload=excluded.workload,
             label=excluded.label, positive_reasoning=excluded.positive_reasoning,
             reason_code=excluded.reason_code, rubric_version=excluded.rubric_version,
             answer_ts=excluded.answer_ts, imported_at=excluded.imported_at""",
        (turn_id, provider, model, workload, label, int(bool(positive_reasoning)),
         reason_code, rubric_version, int(answer_ts or 0), int(time.time())),
    )


def get_high_water_mark(db) -> float:
    row = db.execute(
        "SELECT value FROM outcomes_import_state WHERE key='high_water_mark'"
    ).fetchone()
    return float(row[0]) if row else 0.0


def set_high_water_mark(db, ts: float) -> None:
    db.execute(
        "INSERT INTO outcomes_import_state (key, value) VALUES ('high_water_mark', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (str(ts),),
    )


def reset(db) -> int:
    """Delete every imported outcome row and the high-water mark, so a later
    run after a rubric change starts clean. Scoped to this feature's own
    tables only -- ``events`` (or any other existing table) is never touched."""
    deleted = db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0]
    db.execute("DELETE FROM outcomes")
    db.execute("DELETE FROM outcomes_import_state")
    return deleted


def fetch_outcomes(db, since_ts: float = 0, until_ts: float | None = None) -> list[dict]:
    query = ("SELECT provider, model, workload, label, positive_reasoning, answer_ts "
              "FROM outcomes WHERE answer_ts >= ?")
    params: list = [int(since_ts)]
    if until_ts is not None:
        query += " AND answer_ts < ?"
        params.append(int(until_ts))
    with closing(db.execute(query, params)) as cur:
        rows = cur.fetchall()
    return [
        {"provider": r[0], "model": r[1], "workload": r[2], "label": r[3],
         "positive_reasoning": bool(r[4]), "answer_ts": r[5]}
        for r in rows
    ]


# Live turn labels (turn_outcomes) mapped onto the first-pass vocabulary that
# metrics.py counts. weak_accept (user moved on without complaint) counts as
# accepted here; the plan's open decision #1 suggests 0.5 weight instead.
LIVE_TO_FIRST_PASS = {
    "accepted": "accepted",
    "weak_accept": "accepted",
    "rejected": "rejected_rework",
    "continued": "unknown",
    "abstain": "unknown",
}


def fetch_first_pass_rows(db, since_ts: float = 0) -> list[dict]:
    """Rows for evolution.metrics: live turn_outcomes (mapped labels) plus any
    importer rows in outcomes whose turn_id is not already a live turn."""
    rows = []
    for provider, model, workload, label, positive, ts in db.execute(
            "SELECT provider, model, workload, label, positive_reasoning, ts "
            "FROM turn_outcomes WHERE ts >= ?", (int(since_ts),)):
        rows.append({"provider": provider, "model": model, "workload": workload,
                     "label": LIVE_TO_FIRST_PASS.get(label, "unknown"),
                     "positive_reasoning": bool(positive), "answer_ts": ts})
    for provider, model, workload, label, positive, ts in db.execute(
            "SELECT provider, model, workload, label, positive_reasoning, answer_ts "
            "FROM outcomes WHERE answer_ts >= ? AND turn_id NOT IN "
            "(SELECT turn_id FROM turn_outcomes)", (int(since_ts),)):
        rows.append({"provider": provider, "model": model, "workload": workload,
                     "label": label, "positive_reasoning": bool(positive), "answer_ts": ts})
    return rows


def fetch_outcomes_in_window(since_ts: float, until_ts: float | None = None) -> list[dict]:
    """Convenience: open the real (or HERMES_HOME-sandboxed-in-tests) store and read."""
    with closing(connect()) as db:
        return fetch_outcomes(db, since_ts, until_ts)


# -- live evaluation (turn-level and task-level) --------------------------------

def normalize_model(model: str) -> str:
    """Canonical model name for grouping (``claude-sonnet-5.5`` == ``claude-sonnet-5-5``)."""
    text = re.sub(r"[^a-z0-9]+", "-", str(model or "").strip().lower()).strip("-")
    return text or "unknown"


def upsert_turn_outcome(db, *, turn_id, session, task_id="", ts=0, provider="", model="",
                        workload="", label="", credit=0.0, source="", reason_code="",
                        rubric_version="", positive_reasoning=False, latency_ms=None):
    """Idempotent per turn_id: a later label (e.g. explicit feedback) overwrites."""
    db.execute(
        """INSERT INTO turn_outcomes (turn_id, session, task_id, ts, provider, model, model_norm,
                                      workload, label, credit, source, reason_code,
                                      rubric_version, positive_reasoning, latency_ms, recorded_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(turn_id) DO UPDATE SET
             label=excluded.label, credit=excluded.credit, source=excluded.source,
             reason_code=excluded.reason_code, rubric_version=excluded.rubric_version,
             positive_reasoning=excluded.positive_reasoning,
             latency_ms=COALESCE(excluded.latency_ms, turn_outcomes.latency_ms),
             recorded_at=excluded.recorded_at""",
        (str(turn_id)[:200], str(session)[:200], str(task_id or "")[:200], int(ts or 0),
         provider or "", model or "", normalize_model(model), workload or "", label,
         float(credit), source, reason_code, rubric_version, int(bool(positive_reasoning)),
         None if latency_ms is None else int(latency_ms), int(time.time())),
    )


def get_turn_outcome(db, turn_id):
    return _one(db.execute("SELECT * FROM turn_outcomes WHERE turn_id=?", (str(turn_id)[:200],)))


def refresh_task_outcome(db, task_id, *, closed_ts=None):
    """Recompute a task's rollup from its labeled turns (idempotent)."""
    if not task_id:
        return None
    rows = db.execute(
        "SELECT turn_id, session, model, workload, label, ts FROM turn_outcomes "
        "WHERE task_id=? ORDER BY ts, recorded_at", (task_id,)).fetchall()
    if not rows:
        return None
    first = rows[0]
    labels = [r[4] for r in rows]
    rejections = sum(1 for lb in labels if lb == "rejected")
    resolved = int(labels[-1] in ("accepted", "weak_accept"))
    one_shot = int(len(rows) == 1 and resolved == 1)
    db.execute(
        """INSERT INTO task_outcomes (task_id, session, first_turn_id, first_model, workload,
                                      turns, rejections, resolved, one_shot, started_ts, closed_ts)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(task_id) DO UPDATE SET
             turns=excluded.turns, rejections=excluded.rejections, resolved=excluded.resolved,
             one_shot=excluded.one_shot,
             closed_ts=COALESCE(excluded.closed_ts, task_outcomes.closed_ts)""",
        (task_id, first[1], first[0], first[2], first[3], len(rows), rejections, resolved,
         one_shot, int(first[5] or 0), None if closed_ts is None else int(closed_ts)),
    )
    return {"task_id": task_id, "turns": len(rows), "rejections": rejections,
            "resolved": bool(resolved), "one_shot": bool(one_shot)}


def get_session_turn(db, session):
    """The last delivered turn for ``session`` (pending or already labeled), or None."""
    return _one(db.execute("SELECT * FROM session_last_turn WHERE session=?",
                           (str(session)[:200],)))


def latest_session_turn(db):
    """Most recent delivered turn across all sessions (for explicit feedback without a sid)."""
    return _one(db.execute("SELECT * FROM session_last_turn ORDER BY ts DESC LIMIT 1"))


def record_session_turn(db, session, *, task_id="", turn_id="", provider="", model="",
                        workload="", latency_ms=None, status="pending", ts=0):
    db.execute(
        """INSERT INTO session_last_turn (session, task_id, turn_id, provider, model, workload,
                                          latency_ms, status, ts)
           VALUES (?,?,?,?,?,?,?,?,?)
           ON CONFLICT(session) DO UPDATE SET
             task_id=excluded.task_id, turn_id=excluded.turn_id, provider=excluded.provider,
             model=excluded.model, workload=excluded.workload, latency_ms=excluded.latency_ms,
             status=excluded.status, ts=excluded.ts""",
        (str(session)[:200], str(task_id or "")[:200], str(turn_id or "")[:200], provider or "",
         model or "", workload or "", None if latency_ms is None else int(latency_ms), status,
         int(ts or time.time())),
    )


def set_session_turn_status(db, session, status):
    db.execute("UPDATE session_last_turn SET status=? WHERE session=?",
               (status, str(session)[:200]))


def fetch_turn_outcomes(db, since_ts: float = 0, until_ts: float | None = None) -> list[dict]:
    query = "SELECT * FROM turn_outcomes WHERE ts >= ?"
    params: list = [int(since_ts)]
    if until_ts is not None:
        query += " AND ts < ?"
        params.append(int(until_ts))
    cur = db.execute(query + " ORDER BY ts", params)
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _one(cur):
    row = cur.fetchone()
    return dict(zip([c[0] for c in cur.description], row)) if row else None
