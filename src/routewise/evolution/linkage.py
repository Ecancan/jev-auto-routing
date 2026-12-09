"""Turn/delivered-answer linkage over the existing usage ledger.

Stage 1 (docs/evolution/feasibility.md) design: each inference-kind ledger row
(``routewise.ledger``) may now carry an opaque ``turn_id`` (additive column,
``ledger.record(..., turn_id=...)``), set by ``proxy.py`` from the caller's
``X-Routewise-Turn`` header when present, else a locally-generated id so the row is
still uniquely joinable. A delivered answer is attributable to exactly one
ledger row when its ``turn_id`` has exactly one ``kind='inference'
AND status='complete'`` row; any other count (0, or more than 1, e.g.
concurrent fallback attempts that each somehow completed) is unattributed.

This module is read-only: it never writes to the ledger and never changes
routing. It does not import ``proxy.py`` or ``router.py`` and does not touch
their responsibilities.
"""
from __future__ import annotations

from contextlib import closing
from typing import Iterable, Mapping

from .. import ledger


def fetch_inference_events(since_ts: float = 0) -> list[dict]:
    """``[{kind, status, turn_id}, ...]`` for every ledger row at/after since_ts.

    Not restricted to ``kind='inference'`` so :func:`join_coverage` can also
    report how many ``decision`` rows (which are never the delivered answer)
    were seen, for sanity-checking a dry-run import.
    """
    with closing(ledger.connect()) as db:
        rows = db.execute(
            "SELECT kind, status, turn_id FROM events WHERE ts >= ? ORDER BY id ASC",
            (int(since_ts),),
        ).fetchall()
    return [{"kind": row[0], "status": row[1], "turn_id": row[2] or ""} for row in rows]


def join_coverage(rows: Iterable[Mapping]) -> dict:
    """Pure computation of historical-import join coverage over ledger-shaped rows.

    *rows* items need only ``kind``, ``status`` and ``turn_id`` keys (``ledger``
    column names), so this is reusable for a real ledger query (see
    :func:`ledger_join_coverage`) and for synthetic rows in tests without a
    database. No timestamp-only guessing: a turn is attributed only when its
    turn_id resolves to exactly one completed inference row.

    Returns a dict with:
      inference_events: total kind='inference' rows seen.
      without_turn_id: of those, how many never got an opaque turn_id (older
        rows from before this feature, or a caller/importer that cannot supply
        one) -- these can never be attributed and are excluded from coverage.
      turns_with_id: distinct non-empty turn_id values seen on inference rows.
      attributed_turns: turn_id values with exactly one complete inference row.
      unattributed_turns: turn_id values with zero or more than one complete
        inference row (e.g. every attempt failed, or concurrent fallback
        attempts that cannot be told apart).
      coverage: attributed_turns / turns_with_id, or None if turns_with_id==0.
    """
    complete_counts: dict[str, int] = {}
    turns_with_id: set[str] = set()
    inference_events = 0
    without_turn_id = 0
    for row in rows:
        if row.get("kind") != "inference":
            continue
        inference_events += 1
        turn_id = row.get("turn_id") or ""
        if not turn_id:
            without_turn_id += 1
            continue
        turns_with_id.add(turn_id)
        if row.get("status") == "complete":
            complete_counts[turn_id] = complete_counts.get(turn_id, 0) + 1
    attributed = sum(1 for tid in turns_with_id if complete_counts.get(tid, 0) == 1)
    unattributed = len(turns_with_id) - attributed
    coverage = (attributed / len(turns_with_id)) if turns_with_id else None
    return {
        "inference_events": inference_events,
        "without_turn_id": without_turn_id,
        "turns_with_id": len(turns_with_id),
        "attributed_turns": attributed,
        "unattributed_turns": unattributed,
        "coverage": coverage,
    }


def attributed_turn_ids(rows: Iterable[Mapping]) -> set[str]:
    """Turn ids from *rows* that resolve to exactly one completed inference row."""
    complete_counts: dict[str, int] = {}
    turns_with_id: set[str] = set()
    for row in rows:
        if row.get("kind") != "inference":
            continue
        turn_id = row.get("turn_id") or ""
        if not turn_id:
            continue
        turns_with_id.add(turn_id)
        if row.get("status") == "complete":
            complete_counts[turn_id] = complete_counts.get(turn_id, 0) + 1
    return {tid for tid in turns_with_id if complete_counts.get(tid, 0) == 1}


def ledger_join_coverage(since_ts: float = 0) -> dict:
    """``join_coverage`` computed directly against the local ledger."""
    return join_coverage(fetch_inference_events(since_ts))
