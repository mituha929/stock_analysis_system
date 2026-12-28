"""Store large plan lists separately from frequently updated control data."""

import json
from datetime import datetime, timezone


_VERSION_FIELD = "_plan_storage_version"
_PARKED_KEYS = ("old_plans", "inherited_plans")


def _encode(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def _read_payload(connection):
    row = connection.execute("SELECT payload FROM control WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def _pop_version(state):
    version = state.pop(_VERSION_FIELD, 0)
    if version not in (0, 1):
        raise ValueError(f"Unsupported backfill plan storage version: {version}")
    return version


def _extract_plans(state):
    """Copy the top-level metadata and remove heavy plan lists without mutating callers."""
    state = dict(state)
    plans = {}
    if "plans" in state:
        plans["active"] = state.pop("plans")
    priority = state.get("scheduled_daily_priority")
    if isinstance(priority, dict):
        priority = state["scheduled_daily_priority"] = dict(priority)
        for key in _PARKED_KEYS:
            if key in priority:
                plans[key] = priority.pop(key)
    return state, plans


def read_control(connection, *, include_plans=True):
    state = _read_payload(connection)
    version = _pop_version(state)
    if not version:
        return state if include_plans else _extract_plans(state)[0]
    if not include_plans:
        return state
    for kind, payload in connection.execute("SELECT kind,payload FROM backfill_plan_sets"):
        plans = json.loads(payload)
        if kind == "active":
            state["plans"] = plans
        elif kind in _PARKED_KEYS:
            state["scheduled_daily_priority"][kind] = plans
    return state


def _write_payload(connection, state):
    payload = dict(state, **{_VERSION_FIELD: 1})
    connection.execute("UPDATE control SET payload=? WHERE id=1", (_encode(payload),))


def _encode_plans(plans):
    if not isinstance(plans, list):
        return _encode(plans)
    compact = []
    for plan in plans:
        summary = plan.get("summary")
        if isinstance(summary, dict) and isinstance(summary.get("fresh_job_ids"), list):
            if plan.get("allowed_ids") == summary["fresh_job_ids"]:
                summary = dict(summary)
                del summary["fresh_job_ids"]
                plan = dict(plan, summary=summary)
        compact.append(plan)
    return _encode(compact)


def write_control(connection, state):
    """Use the caller's transaction for both metadata and plan changes."""
    metadata, plans = _extract_plans(state)
    connection.execute("CREATE TABLE IF NOT EXISTS backfill_plan_sets (kind TEXT PRIMARY KEY, payload TEXT NOT NULL)")
    for kind in ("active", *_PARKED_KEYS):
        if kind in plans:
            connection.execute(
                "INSERT INTO backfill_plan_sets(kind,payload) VALUES(?,?) "
                "ON CONFLICT(kind) DO UPDATE SET payload=excluded.payload WHERE payload<>excluded.payload",
                (kind, _encode_plans(plans[kind])),
            )
        else:
            connection.execute("DELETE FROM backfill_plan_sets WHERE kind=?", (kind,))
    _write_payload(connection, metadata)


def write_progress(connection, values):
    if {"plans", "scheduled_daily_priority", _VERSION_FIELD} & values.keys():
        raise ValueError("Plan changes require a full backfill control transaction")
    state = _read_payload(connection)
    version = _pop_version(state)
    state.update(values, updated_at=datetime.now(timezone.utc).isoformat())
    if version:
        _write_payload(connection, state)
    else:
        write_control(connection, state)
        state, _ = _extract_plans(state)
    return state


def progress_snapshot(control):
    """Support existing substitute control objects used by offline callers."""
    reader = getattr(type(control), "progress_snapshot", None)
    return reader(control) if reader is not None else control.snapshot()


def update_progress(control, **values):
    writer = getattr(type(control), "update_progress", None)
    return writer(control, **values) if writer is not None else control.update(**values)
