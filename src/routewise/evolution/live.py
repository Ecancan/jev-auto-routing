"""Live, task-based evaluation of delivered answers (docs/evolution/live-evaluation-plan.md).

The proxy calls two hooks:

``observe_request(sid, messages)``  before routing. When the request carries a
    NEW user message, the session's previous delivered turn is labeled from it
    (accept / weak accept on topic change / reject / regenerate), and the task
    boundary is decided. Tool-call continuations only reuse the current turn.
``turn_delivered(sid, ctx, ...)``   after a completed upstream answer; marks the
    turn as awaiting the user's reaction and stores the answering model.

``record_feedback`` handles explicit ``/routewise good|bad`` feedback.

Nothing here ever stores message text, and nothing here may break a reply:
the proxy wraps every call. Routing is not influenced (``routing_mode`` stays
off/shadow until P4).
"""
from __future__ import annotations

from contextlib import closing
import time

from . import classifier, store

# Session row statuses.
AWAITING = "awaiting"     # user message seen, no completed answer yet
DELIVERED = "delivered"   # answer delivered, waiting for the user's reaction
LABELED = "labeled"       # previous answer already labeled (implicit or explicit)

FEEDBACK_LABELS = {"good": "accepted", "bad": "rejected"}


def enabled(cfg) -> bool:
    evo = (cfg or {}).get("evolution") or {}
    return bool(evo.get("live_labeling", True))


def _role(message):
    return message.get("role") if isinstance(message, dict) else None


def _text(message):
    content = message.get("content", "") if isinstance(message, dict) else ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content
                         if isinstance(p, dict) and isinstance(p.get("text"), str))
    return ""


def _label_turn(db, row, label, reason_code, *, source, positive_reasoning=False, new_task=False,
                rubric_version=classifier.LIVE_RUBRIC_VERSION, now=None):
    credit = classifier.REACTION_CREDIT.get(label)
    store.upsert_turn_outcome(
        db, turn_id=row["turn_id"], session=row["session"], task_id=row["task_id"], ts=row["ts"],
        provider=row["provider"], model=row["model"], workload=row["workload"], label=label,
        credit=0.0 if credit is None else credit, source=source, reason_code=reason_code,
        rubric_version=rubric_version, positive_reasoning=positive_reasoning,
        latency_ms=row.get("latency_ms"))
    store.refresh_task_outcome(db, row["task_id"], closed_ts=(now or time.time()) if new_task else None)


def observe_request(sid, messages, *, failure_signal=None, now=None):
    """Label the previous turn if this request carries a new user message.

    Returns ``{"turn_id", "task_id", "label"}`` for the turn this request
    serves (``label`` is what was assigned to the previous turn, or None)."""
    now = now or time.time()
    users = [m for m in messages if _role(m) == "user"]
    n_user = len(users)
    turn_id = f"{sid}:{n_user}"
    with closing(store.connect()) as db, db:
        row = store.get_session_turn(db, sid)
        if _role(messages[-1]) != "user":
            # Tool-call continuation of the current turn: nothing new from the user.
            if row:
                return {"turn_id": row["turn_id"], "task_id": row["task_id"], "label": None}
            store.record_session_turn(db, sid, task_id=turn_id, turn_id=turn_id, status=AWAITING, ts=now)
            return {"turn_id": turn_id, "task_id": turn_id, "label": None}

        latest = _text(users[-1])
        label = None
        task_id = turn_id  # default: this message starts a new task
        if row and row["turn_id"] == turn_id:
            # Same user message again (regenerate / client retry).
            task_id = row["task_id"]
            if row["status"] == DELIVERED:
                label = "rejected"
                _label_turn(db, row, label, "regenerate", source="implicit", now=now)
            store.record_session_turn(db, sid, task_id=task_id, turn_id=turn_id, provider=row["provider"],
                                      model=row["model"], workload=row["workload"], status=AWAITING, ts=now)
            return {"turn_id": turn_id, "task_id": task_id, "label": label}

        if row:
            reaction = classifier.classify_reaction(latest)
            if failure_signal and (reaction is None or reaction.label != "rejected"):
                reaction = classifier.Reaction("rejected", False, "failure_signal", new_task=False)
            if reaction is None:
                task_id = row["task_id"] or turn_id
            else:
                task_id = turn_id if reaction.new_task else (row["task_id"] or turn_id)
                if row["status"] == DELIVERED:
                    label = reaction.label
                    _label_turn(db, row, label, reaction.reason_code, source="implicit",
                                positive_reasoning=reaction.positive_reasoning,
                                new_task=reaction.new_task, now=now)
                elif reaction.new_task and row["task_id"]:
                    store.refresh_task_outcome(db, row["task_id"], closed_ts=now)
        store.record_session_turn(db, sid, task_id=task_id, turn_id=turn_id, status=AWAITING, ts=now)
    return {"turn_id": turn_id, "task_id": task_id, "label": label}


def turn_delivered(sid, ctx, *, provider, model, workload, latency_ms=None, now=None):
    """A completed answer reached the client: it now awaits the user's reaction.

    Tool-loop calls of one turn accumulate latency; the last answering model wins."""
    if not ctx:
        return
    now = now or time.time()
    with closing(store.connect()) as db, db:
        row = store.get_session_turn(db, sid)
        total = latency_ms
        if row and row["turn_id"] == ctx["turn_id"] and row.get("latency_ms") is not None and latency_ms is not None:
            total = int(row["latency_ms"]) + int(latency_ms)
        status = row["status"] if row and row["turn_id"] == ctx["turn_id"] and row["status"] == LABELED else DELIVERED
        store.record_session_turn(db, sid, task_id=ctx["task_id"], turn_id=ctx["turn_id"], provider=provider,
                                  model=model, workload=workload, latency_ms=total, status=status, ts=now)


def record_feedback(verdict, *, session="", turn_id="", now=None):
    """Explicit feedback (``/routewise good|bad``) on a session's last delivered turn.

    Overrides any implicit label for that turn. Returns the labeled turn summary,
    or None when there is no delivered turn to attach it to."""
    label = FEEDBACK_LABELS.get(str(verdict or "").strip().lower())
    if label is None:
        raise ValueError("verdict must be 'good' or 'bad'")
    now = now or time.time()
    with closing(store.connect()) as db, db:
        if turn_id:
            row = store.get_turn_outcome(db, turn_id)
            if row is None:  # not labeled yet: is it some session's current turn?
                sess = store.get_session_turn(db, session or str(turn_id).rsplit(":", 1)[0])
                row = sess if sess and sess["turn_id"] == turn_id else None
        elif session:
            row = store.get_session_turn(db, session)
        else:
            row = store.latest_session_turn(db)
        if row is None or not row.get("model"):
            return None
        _label_turn(db, row, label, "explicit_" + verdict.strip().lower(), source="explicit",
                    rubric_version="explicit-v1", now=now)
        if row.get("status") is not None:  # a session_last_turn row: don't re-label it implicitly
            store.set_session_turn_status(db, row["session"], LABELED)
    return {"turn_id": row["turn_id"], "task_id": row["task_id"], "provider": row["provider"],
            "model": row["model"], "label": label}


def summary(hours=168, now=None):
    """Per-model live evaluation over a rolling window (aggregates only, no text).

    Quality (labeled turns, credit-weighted acceptance, one-shot tasks) is kept
    apart from reliability (call error rate by error_class) and latency. Cost
    per completed call comes from the ledger; ``value_score`` = acceptance
    discounted by relative cost, so a cheap model with equal acceptance ranks
    higher (only reported here; routing stays untouched until P4)."""
    now = int(now or time.time())
    hours = max(1, min(int(hours), 24 * 90))
    since = now - hours * 3600
    models: dict[str, dict] = {}

    def bucket(model):
        key = store.normalize_model(model)
        return models.setdefault(key, {
            "model": key, "providers": set(), "turns": 0, "scored": 0, "credit": 0.0,
            "accepted": 0, "weak_accept": 0, "rejected": 0, "continued": 0, "latency": [],
            "tasks": 0, "one_shot": 0, "resolved": 0, "calls": 0, "errors": 0,
            "error_classes": {}, "cost": 0.0, "cost_calls": 0})

    with closing(store.connect()) as db:
        for t in store.fetch_turn_outcomes(db, since):
            b = bucket(t["model"])
            b["providers"].add(t["provider"])
            b["turns"] += 1
            if t["label"] in b:
                b[t["label"]] += 1
            if classifier.REACTION_CREDIT.get(t["label"]) is not None:
                b["scored"] += 1
                b["credit"] += float(t["credit"] or 0)
            if t["latency_ms"] is not None:
                b["latency"].append(int(t["latency_ms"]))
        for first_model, resolved, one_shot in db.execute(
                "SELECT first_model, resolved, one_shot FROM task_outcomes WHERE started_ts>=?", (since,)):
            b = bucket(first_model)
            b["tasks"] += 1
            b["resolved"] += int(resolved or 0)
            b["one_shot"] += int(one_shot or 0)
        for provider, model, status, err, cost in db.execute(
                "SELECT provider, model, status, COALESCE(error_class,''), cost_usd FROM events "
                "WHERE kind='inference' AND ts>=?", (since,)):
            b = bucket(model)
            b["providers"].add(provider)
            b["calls"] += 1
            if status != "complete":
                b["errors"] += 1
                cls = err or "unclassified"
                b["error_classes"][cls] = b["error_classes"].get(cls, 0) + 1
            elif cost is not None:
                b["cost"] += float(cost)
                b["cost_calls"] += 1

    costs = [b["cost"] / b["cost_calls"] for b in models.values() if b["cost_calls"]]
    max_cost = max(costs) if costs else 0.0
    rows = []
    for b in models.values():
        acceptance = b["credit"] / b["scored"] if b["scored"] else None
        avg_cost = b["cost"] / b["cost_calls"] if b["cost_calls"] else None
        # Unknown cost (subscription calls report none) is not penalized.
        cost_factor = 1.0 - 0.5 * (avg_cost / max_cost) if avg_cost is not None and max_cost > 0 else 1.0
        lat = sorted(b["latency"])
        rows.append({
            "model": b["model"], "providers": sorted(p for p in b["providers"] if p),
            "turns": b["turns"], "scored": b["scored"], "accepted": b["accepted"],
            "weak_accept": b["weak_accept"], "rejected": b["rejected"], "continued": b["continued"],
            "acceptance": None if acceptance is None else round(acceptance, 4),
            "value_score": None if acceptance is None else round(acceptance * cost_factor, 4),
            "tasks": b["tasks"], "resolved_tasks": b["resolved"], "one_shot_tasks": b["one_shot"],
            "one_shot_rate": round(b["one_shot"] / b["tasks"], 4) if b["tasks"] else None,
            "calls": b["calls"], "errors": b["errors"],
            "error_rate": round(b["errors"] / b["calls"], 4) if b["calls"] else None,
            "error_classes": b["error_classes"],
            "avg_cost_usd": None if avg_cost is None else round(avg_cost, 6),
            "latency_p50_ms": lat[len(lat) // 2] if lat else None,
        })
    rows.sort(key=lambda r: (r["scored"], r["calls"]), reverse=True)
    return {"hours": hours, "since": since, "until": now, "rows": rows}
