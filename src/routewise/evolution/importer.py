"""Offline, opt-in historical importer: Hermes session storage -> outcomes.

Never run automatically and never run by the live service -- this module
has no effect until its CLI (``python -m routewise.evolution.importer``) is
invoked by a human. It only ever opens the Hermes session database
READ-ONLY (``sqlite3`` URI ``mode=ro``); it never writes to or deletes from
that database.

Schema assumption, stated plainly (see ``docs/evolution/feasibility.md``):
Hermes's canonical transcript store is a per-owner sqlite ``state.db`` whose
message rows carry (at minimum) ``session_id, role, content,
platform_message_id, timestamp``. Stage 1 verified those FIELD NAMES on this
machine's own Hermes agent but did not pin down one universal TABLE name
across Hermes versions/installs, so the table name is a CLI flag
(``--table``, default ``messages``) rather than a hardcoded guess -- running
with the wrong table name fails loudly (sqlite ``OperationalError``), it
never silently reports zero coverage as if that were a real result.

Turn-id derivation: stage 1's ``proxy.py`` threads an opaque ``turn_id``
(from the caller's ``X-Routewise-Turn`` header, when sent) onto every ledger row
for one HTTP call. The feasibility doc's documented contract is that an
opted-in Hermes session SHOULD send a value "derived from the
platform_message_id it is about to persist for the delivered answer". No
Hermes-side change exists yet (stage 1, carried forward) to actually send
that header, so this importer assumes the straightforward derivation,
turn_id == platform_message_id verbatim, and documents it as exactly that:
an assumption, not a discovery. Until Hermes is wired to send
``X-Routewise-Turn``, real-world dry runs against a live ledger will legitimately
report low/zero join coverage -- that is an honest result of the stated
blocker, not a bug in this module. See
~/.hermes/cache/scratch/jev-evolution-stage2-blockers.md.

Content handling: message text is read from the session database only long
enough, in memory, to build the per-session subsequent-user-message list
handed to ``classifier.classify_first_answer()``. Only the classifier's
label/reason_code/rubric_version/positive_reasoning plus route metadata and
timestamps are ever written to ``outcomes`` (``store.py``). This module
never logs, prints, or persists raw message content anywhere.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import sqlite3
import sys
import time
from typing import Iterable, Mapping

from .. import ledger
from . import classifier, store


def read_message_rows(sessions_db_path: str, table: str = "messages", since_ts: float = 0) -> list[dict]:
    """Read-only query against the real Hermes session database.

    Opened with sqlite3's ``mode=ro`` URI so a bug here cannot write to, or
    delete from, the source database. Returns plain dicts with exactly the
    columns this module needs; nothing else is read out of the row.
    """
    uri = f"file:{sessions_db_path}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        query = (
            f"SELECT rowid AS _order, session_id, role, content, "  # noqa: S608 (table is an operator-supplied flag, not user input)
            f"COALESCE(platform_message_id, message_id) AS platform_message_id, timestamp "
            f"FROM {table} WHERE timestamp >= ? ORDER BY session_id, _order ASC"
        )
        rows = db.execute(query, (since_ts,)).fetchall()
    return [dict(row) for row in rows]


def extract_sessions(rows: Iterable[Mapping]) -> dict:
    """Pure function, no I/O: group message rows by session, and for each
    session that has a first delivered assistant answer, return that
    answer's identifier/timestamp plus the ORDERED list of the user messages
    that followed it (never any message before it, never tool/assistant
    messages -- the classifier consumes only the user's own subsequent
    turns). Rows must already be in append order (stage 1: "append order,
    not wall-clock arrival, is authoritative").

    A session with no assistant message at all (e.g. abandoned mid-draft)
    has nothing to classify and is excluded entirely -- it is not a
    candidate for "unattributed" (that label is for an answer that WAS
    delivered but could not be joined to a ledger row).
    """
    sessions: dict[str, list[Mapping]] = {}
    for row in rows:
        sid = row.get("session_id")
        if not sid:
            continue
        sessions.setdefault(sid, []).append(row)

    out: dict[str, dict] = {}
    for sid, msgs in sessions.items():
        first_answer_idx = next((i for i, m in enumerate(msgs) if m.get("role") == "assistant"), None)
        if first_answer_idx is None:
            continue
        answer = msgs[first_answer_idx]
        subsequent = [
            str(m.get("content") or "")
            for m in msgs[first_answer_idx + 1:]
            if m.get("role") == "user"
        ]
        out[sid] = {
            "answer_platform_id": answer.get("platform_message_id") or None,
            "answer_ts": answer.get("timestamp") or 0,
            "subsequent_messages": subsequent,
        }
    return out


def fetch_ledger_rows_for_turns(turn_ids: Iterable[str]) -> dict:
    """{turn_id: {"provider", "model", "workload"}} for turn_ids that are
    attributable per stage 1's exact rule (linkage.py): exactly one
    ``kind='inference' AND status='complete'`` ledger row. A turn_id with
    zero or more than one such row is simply absent from the result -- no
    timestamp-only guessing, ever."""
    turn_ids = [t for t in turn_ids if t]
    if not turn_ids:
        return {}
    placeholders = ",".join("?" for _ in turn_ids)
    with closing(ledger.connect()) as db:
        rows = db.execute(
            f"SELECT turn_id, provider, model, workload, status FROM events "
            f"WHERE kind='inference' AND turn_id IN ({placeholders})",
            turn_ids,
        ).fetchall()
    by_turn: dict[str, list[tuple]] = {}
    for turn_id, provider, model, workload, status in rows:
        by_turn.setdefault(turn_id, []).append((provider, model, workload, status))
    result = {}
    for turn_id, entries in by_turn.items():
        completes = [e for e in entries if e[3] == "complete"]
        if len(completes) == 1:
            provider, model, workload, _ = completes[0]
            result[turn_id] = {"provider": provider, "model": model, "workload": workload}
    return result


@dataclass(frozen=True)
class ImportReport:
    mode: str  # "dry_run" | "apply" | "reset"
    sessions_found: int = 0
    sessions_with_answer: int = 0
    attributed: int = 0
    unattributed: int = 0
    imported: int = 0
    deleted: int = 0
    coverage: float | None = None

    def as_dict(self) -> dict:
        return {
            "mode": self.mode, "sessions_found": self.sessions_found,
            "sessions_with_answer": self.sessions_with_answer, "attributed": self.attributed,
            "unattributed": self.unattributed, "imported": self.imported, "deleted": self.deleted,
            "coverage": self.coverage,
        }


def run_import(sessions_db_path: str, *, table: str = "messages", dry_run: bool = True,
                since_ts: float | None = None) -> ImportReport:
    """Dry-run (default) reports join coverage and writes nothing. ``dry_run=False``
    upserts classified outcomes and advances the high-water mark; running it
    twice over the same data reproduces the same end state (idempotent
    upsert keyed by turn_id), and a later call only re-scans sessions at/after
    the previous run's high-water mark (resumable)."""
    resume_from = since_ts
    if resume_from is None:
        if dry_run:
            resume_from = 0.0
        else:
            with closing(store.connect()) as db:
                resume_from = store.get_high_water_mark(db)

    rows = read_message_rows(sessions_db_path, table=table, since_ts=resume_from)
    sessions = extract_sessions(rows)
    sessions_found = len(sessions)
    candidates = {sid: s for sid, s in sessions.items() if s["answer_platform_id"]}
    turn_ids = {s["answer_platform_id"] for s in candidates.values()}
    attribution = fetch_ledger_rows_for_turns(turn_ids)
    attributed_sessions = {sid: s for sid, s in candidates.items() if s["answer_platform_id"] in attribution}
    unattributed_sessions = {sid: s for sid, s in sessions.items() if sid not in attributed_sessions}
    coverage = (len(attributed_sessions) / sessions_found) if sessions_found else None

    imported = 0
    if not dry_run:
        max_ts_seen = resume_from
        with closing(store.connect()) as db, db:
            for sid, s in attributed_sessions.items():
                turn_id = s["answer_platform_id"]
                route = attribution[turn_id]
                result = classifier.classify_first_answer(s["subsequent_messages"])
                store.upsert_outcome(
                    db, turn_id=turn_id, provider=route["provider"], model=route["model"],
                    workload=route["workload"], label=result.label,
                    positive_reasoning=result.positive_reasoning, reason_code=result.reason_code,
                    rubric_version=result.rubric_version, answer_ts=s["answer_ts"],
                )
                imported += 1
                max_ts_seen = max(max_ts_seen, s["answer_ts"] or 0)
            for sid, s in unattributed_sessions.items():
                # Delivered-but-unjoinable: marked per stage 1's rule, never
                # guessed into a specific provider/model.
                store.upsert_outcome(
                    db, turn_id=f"unattributed:{sid}", provider=store.UNATTRIBUTED_BUCKET,
                    model=store.UNATTRIBUTED_BUCKET, workload=store.UNATTRIBUTED_BUCKET,
                    label=store.UNATTRIBUTED_LABEL, positive_reasoning=False,
                    reason_code="no_attributable_ledger_row", rubric_version=classifier.RUBRIC_VERSION,
                    answer_ts=s["answer_ts"],
                )
                imported += 1
                max_ts_seen = max(max_ts_seen, s["answer_ts"] or 0)
            store.set_high_water_mark(db, max_ts_seen)

    return ImportReport(
        mode="dry_run" if dry_run else "apply",
        sessions_found=sessions_found,
        sessions_with_answer=len(candidates),
        attributed=len(attributed_sessions),
        unattributed=len(unattributed_sessions),
        imported=imported,
        coverage=coverage,
    )


def run_reset() -> ImportReport:
    """Delete only this feature's own imported rows (and its high-water
    mark); ``events`` and every other existing table are untouched."""
    with closing(store.connect()) as db, db:
        deleted = store.reset(db)
    return ImportReport(mode="reset", deleted=deleted)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m routewise.evolution.importer",
        description="Offline, opt-in importer: Hermes sessions -> outcomes (never auto-run).",
    )
    parser.add_argument("--sessions-db", help="path to the Hermes session sqlite database (required unless --reset)")
    parser.add_argument("--table", default="messages", help="message table name in that database (default: messages)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="report join coverage only; write nothing (default)")
    mode.add_argument("--apply", action="store_true", help="actually import and upsert outcomes")
    mode.add_argument("--reset", action="store_true", help="delete all previously imported outcomes and exit")
    parser.add_argument("--since", type=float, default=None,
                         help="override the resume point (unix ts); default is the stored high-water mark for --apply, 0 for --dry-run")
    args = parser.parse_args(argv)

    if args.reset:
        report = run_reset()
    else:
        if not args.sessions_db:
            parser.error("--sessions-db is required unless --reset")
        report = run_import(args.sessions_db, table=args.table, dry_run=not args.apply, since_ts=args.since)

    import json
    print(json.dumps(report.as_dict(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
