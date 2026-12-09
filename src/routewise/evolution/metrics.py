"""Aggregate first-pass acceptance metrics, grouped by provider/model/workload.

Pure functions over outcome dicts (``store.fetch_outcomes``-shaped). No I/O,
no sqlite here -- read-only analytics on data already in memory, exactly
the shape the aggregate API endpoint (``management.py``) and its tests need.

Definitions (``docs/session-evolution-plan.md`` step 4):
  A (accepted)         attributable first answers explicitly accepted
                        without correction.
  R (rejected_rework)  attributable first answers explicitly rejected or
                        requiring rework.
  first_pass_rate      A / (A + R); None if that denominator is 0.
  positive_reasoning   counted separately; may overlap with A or R; never an
                        extra acceptance vote.
  unknown              attributable answers with no unambiguous verdict
                        (classifier labels 'unknown' or 'abstain').
  unattributed         delivered answers that could not be joined to a
                        ledger row at all (the importer's own synthetic
                        ("unattributed", "unattributed", "unattributed")
                        bucket -- it never appears mixed into a real
                        provider/model/workload group).
  coverage             (A + R) / (A + R + unknown) for that group; i.e. the
                        share of attributable answers that got an explicit
                        verdict. None if that group has no attributable rows.
  evolution/delta_pp   percentage-point difference between this window's
                        first_pass_rate and the prior window's, for the same
                        (provider, model, workload); None whenever either
                        window's rate is None or either window's sample
                        (A + R) is below ``min_sample``.
"""
from __future__ import annotations

from typing import Iterable, Mapping

DEFAULT_MIN_SAMPLE = 10


def _window_stats(rows: Iterable[Mapping]) -> dict:
    rows = list(rows)
    accepted = sum(1 for r in rows if r["label"] == "accepted")
    rejected = sum(1 for r in rows if r["label"] == "rejected_rework")
    unknown = sum(1 for r in rows if r["label"] in ("unknown", "abstain"))
    unattributed = sum(1 for r in rows if r["label"] == "unattributed")
    positive_reasoning = sum(1 for r in rows if r.get("positive_reasoning"))
    sample = accepted + rejected
    total_attributable = accepted + rejected + unknown
    first_pass_rate = (accepted / sample) if sample else None
    coverage = (sample / total_attributable) if total_attributable else None
    return {
        "accepted": accepted, "rejected_rework": rejected, "positive_reasoning": positive_reasoning,
        "unknown": unknown, "unattributed": unattributed, "coverage": coverage,
        "first_pass_rate": first_pass_rate, "sample": sample,
    }


def _window_payload(stats: dict, window_start: int, window_end: int) -> dict:
    return {
        "accepted": stats["accepted"],
        "rejected_rework": stats["rejected_rework"],
        "positive_reasoning": stats["positive_reasoning"],
        "unknown": stats["unknown"],
        "unattributed": stats["unattributed"],
        "coverage": stats["coverage"],
        "first_pass_rate": stats["first_pass_rate"],
        "window_start": window_start,
        "window_end": window_end,
    }


def compute_aggregate(
    rows: Iterable[Mapping],
    *,
    window_start: int,
    window_end: int,
    prior_window_start: int,
    prior_window_end: int,
    min_sample: int = DEFAULT_MIN_SAMPLE,
) -> list[dict]:
    """One row per (provider, model, workload) seen in either window.

    Every field here is numeric/aggregate only -- never a transcript, a
    prompt, or any per-message payload; the shape matches
    ``docs/session-evolution-plan.md``'s "Dashboard surface" section
    exactly, with ``prior_window`` nested for the same group.
    """
    rows = list(rows)
    cur_rows = [r for r in rows if window_start <= r["answer_ts"] < window_end]
    prior_rows = [r for r in rows if prior_window_start <= r["answer_ts"] < prior_window_end]

    def _key(r: Mapping) -> tuple:
        return (r["provider"], r["model"], r["workload"])

    groups = sorted({_key(r) for r in cur_rows} | {_key(r) for r in prior_rows})

    out = []
    for provider, model, workload in groups:
        cur_stats = _window_stats(r for r in cur_rows if _key(r) == (provider, model, workload))
        prior_stats = _window_stats(r for r in prior_rows if _key(r) == (provider, model, workload))

        delta_pp = None
        if (
            cur_stats["sample"] >= min_sample
            and prior_stats["sample"] >= min_sample
            and cur_stats["first_pass_rate"] is not None
            and prior_stats["first_pass_rate"] is not None
        ):
            delta_pp = round((cur_stats["first_pass_rate"] - prior_stats["first_pass_rate"]) * 100, 1)

        row = {"provider": provider, "model": model, "workload": workload,
               **_window_payload(cur_stats, window_start, window_end)}
        row["prior_window"] = _window_payload(prior_stats, prior_window_start, prior_window_end)
        row["delta_pp"] = delta_pp
        row["min_sample"] = min_sample
        out.append(row)
    return out
