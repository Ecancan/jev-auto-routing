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


def fetch_outcomes_in_window(since_ts: float, until_ts: float | None = None) -> list[dict]:
    """Convenience: open the real (or HERMES_HOME-sandboxed-in-tests) store and read."""
    with closing(connect()) as db:
        return fetch_outcomes(db, since_ts, until_ts)
