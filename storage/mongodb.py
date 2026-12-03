"""MongoDB access: service KPIs and metric windows, spans, incidents (database `sentinel`).

Data contract: docs/data-model.md.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING, MongoClient, ReplaceOne, ReturnDocument
from pymongo.database import Database
from pymongo.errors import BulkWriteError

from common.config import get_settings

DB_NAME = os.environ.get("MONGODB_DB", "sentinel")
METRIC_WINDOWS = "metric_windows"
SERVICE_KPIS = "service_kpis"
SPANS = "spans"
INCIDENTS = "incidents"
EXPERIMENTS = "experiments"
AUDIT = "audit"


@lru_cache(maxsize=1)
def get_db() -> Database:
    client = MongoClient(get_settings().mongodb_uri, serverSelectionTimeoutMS=10_000, tz_aware=True)
    return client[DB_NAME]


def _ttl(collection, field: str, seconds: int) -> None:
    """Create or update a TTL index (collMod when only the expiry changed)."""
    name = f"ttl_{field}"
    info = collection.index_information().get(name)
    if info is None:
        collection.create_index([(field, ASCENDING)], name=name, expireAfterSeconds=seconds)
    elif info.get("expireAfterSeconds") != seconds:
        collection.database.command(
            "collMod", collection.name, index={"name": name, "expireAfterSeconds": seconds}
        )


def ensure_indexes() -> None:
    d = get_db()
    metrics_days = int(os.environ.get("METRICS_RETENTION_DAYS", "7"))
    span_hours = int(os.environ.get("SPAN_TTL_HOURS", "6"))

    d[METRIC_WINDOWS].create_index(
        [("service", ASCENDING), ("metric", ASCENDING), ("window_start", ASCENDING)],
        unique=True,
        name="uniq_series_window",
    )
    d[METRIC_WINDOWS].create_index(
        [("metric", ASCENDING), ("window_start", DESCENDING)], name="metric_time"
    )
    _ttl(d[METRIC_WINDOWS], "window_start", metrics_days * 86400)

    d[SERVICE_KPIS].create_index(
        [("service", ASCENDING), ("window_start", ASCENDING)],
        unique=True,
        name="uniq_service_window",
    )
    d[SERVICE_KPIS].create_index([("window_start", DESCENDING)], name="time")
    _ttl(d[SERVICE_KPIS], "window_end", metrics_days * 86400)

    d[SPANS].create_index(
        [("trace_id", ASCENDING), ("span_id", ASCENDING)], unique=True, name="uniq_span"
    )
    d[SPANS].create_index([("service", ASCENDING), ("start", DESCENDING)], name="service_time")
    d[SPANS].create_index(
        [("service", ASCENDING), ("status_code", ASCENDING), ("start", DESCENDING)],
        name="service_status_time",
    )
    d[SPANS].create_index(
        [("start", DESCENDING), ("duration_ms", DESCENDING)], name="time_duration"
    )
    _ttl(d[SPANS], "start", span_hours * 3600)

    d[INCIDENTS].create_index(
        [("status", ASCENDING), ("created_at", DESCENDING)], name="status_time"
    )
    d[INCIDENTS].create_index(
        [("service", ASCENDING), ("created_at", DESCENDING)], name="service_time"
    )
    d[INCIDENTS].create_index([("actions.status", ASCENDING)], name="action_status")
    backfill_action_ids()
    d[EXPERIMENTS].create_index([("start", DESCENDING)], name="start")
    d[AUDIT].create_index([("time", DESCENDING)], name="time")
    d[AUDIT].create_index([("target", ASCENDING), ("time", DESCENDING)], name="target_time")
    _ttl(d[AUDIT], "time", int(os.environ.get("AUDIT_RETENTION_DAYS", "30")) * 86400)


# ------------------------------------------------------------------ writes
def upsert_metric_windows(docs: list[dict]) -> int:
    if not docs:
        return 0
    ops = [
        ReplaceOne(
            {"service": d["service"], "metric": d["metric"], "window_start": d["window_start"]},
            d,
            upsert=True,
        )
        for d in docs
    ]
    return get_db()[METRIC_WINDOWS].bulk_write(ops, ordered=False).upserted_count


def upsert_kpis(docs: list[dict]) -> int:
    if not docs:
        return 0
    ops = [
        ReplaceOne({"service": d["service"], "window_start": d["window_start"]}, d, upsert=True)
        for d in docs
    ]
    return get_db()[SERVICE_KPIS].bulk_write(ops, ordered=False).upserted_count


def insert_spans(docs: list[dict]) -> int:
    """Insert spans; duplicates (redelivered Kafka messages) are ignored."""
    if not docs:
        return 0
    try:
        return len(get_db()[SPANS].insert_many(docs, ordered=False).inserted_ids)
    except BulkWriteError as e:
        non_dup = [w for w in e.details.get("writeErrors", []) if w.get("code") != 11000]
        if non_dup:
            raise
        return e.details.get("nInserted", 0)


# ------------------------------------------------------------------- reads
def _now() -> datetime:
    return datetime.now(UTC)


def get_kpi_history(service: str, minutes: int = 60, until: datetime | None = None) -> list[dict]:
    until = until or _now()
    return list(
        get_db()[SERVICE_KPIS]
        .find(
            {
                "service": service,
                "window_start": {"$gte": until - timedelta(minutes=minutes), "$lt": until},
            },
            {"_id": 0},
        )
        .sort("window_start", ASCENDING)
    )


def get_latest_kpis() -> list[dict]:
    """Last closed window of every service seen in the last 10 minutes."""
    pipeline = [
        {"$match": {"window_start": {"$gte": _now() - timedelta(minutes=10)}}},
        {"$sort": {"window_start": -1}},
        {"$group": {"_id": "$service", "doc": {"$first": "$$ROOT"}}},
        {"$replaceRoot": {"newRoot": "$doc"}},
        {"$project": {"_id": 0}},
        {"$sort": {"service": 1}},
    ]
    return list(get_db()[SERVICE_KPIS].aggregate(pipeline))


def get_metric_history(service: str, metric: str, minutes: int = 60) -> list[dict]:
    since = _now() - timedelta(minutes=minutes)
    return list(
        get_db()[METRIC_WINDOWS]
        .find({"service": service, "metric": metric, "window_start": {"$gte": since}}, {"_id": 0})
        .sort("window_start", ASCENDING)
    )


def get_trace(trace_id: str) -> list[dict]:
    return list(get_db()[SPANS].find({"trace_id": trace_id}, {"_id": 0}).sort("start", ASCENDING))


def get_error_spans(
    service: str | None, since: datetime, until: datetime | None = None, limit: int = 50
) -> list[dict]:
    q: dict = {"status_code": "ERROR", "start": {"$gte": since, "$lt": until or _now()}}
    if service:
        q["service"] = service
    return list(
        get_db()[SPANS].find(q, {"_id": 0, "events": 0}).sort("start", DESCENDING).limit(limit)
    )


def get_slowest_spans(
    service: str | None, since: datetime, until: datetime | None = None, limit: int = 20
) -> list[dict]:
    q: dict = {"start": {"$gte": since, "$lt": until or _now()}}
    if service:
        q["service"] = service
    return list(
        get_db()[SPANS]
        .find(q, {"_id": 0, "events": 0})
        .sort("duration_ms", DESCENDING)
        .limit(limit)
    )


def error_summary(since: datetime, until: datetime | None = None) -> list[dict]:
    """Error spans grouped by service and span name, most frequent first."""
    pipeline = [
        {"$match": {"status_code": "ERROR", "start": {"$gte": since, "$lt": until or _now()}}},
        {
            "$group": {
                "_id": {"service": "$service", "name": "$name"},
                "count": {"$sum": 1},
                "example_trace": {"$first": "$trace_id"},
                "message": {"$first": "$status_message"},
            }
        },
        {"$sort": {"count": -1}},
        {"$limit": 50},
    ]
    return [
        {
            "service": r["_id"]["service"],
            "name": r["_id"]["name"],
            "count": r["count"],
            "example_trace": r["example_trace"],
            "message": r["message"],
        }
        for r in get_db()[SPANS].aggregate(pipeline)
    ]


# --------------------------------------------------------------- incidents
# Shape: storage/schemas/incident.schema.json. `created_at` / `updated_at` are UTC Dates.
def _out(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is not None:
        doc["id"] = str(doc.pop("_id"))
    return doc


def insert_incident(incident: dict[str, Any]) -> str:
    now = _now()
    doc = {"status": "open", "report": None, "actions": [], **incident}
    doc["actions"] = assign_action_ids(doc.get("actions") or [])
    doc.setdefault("created_at", now)
    doc["updated_at"] = now
    return str(get_db()[INCIDENTS].insert_one(doc).inserted_id)


def list_incidents(
    limit: int = 50, status: str | None = None, service: str | None = None
) -> list[dict[str, Any]]:
    q: dict[str, Any] = {}
    if status:
        q["status"] = status
    if service:
        q["service"] = service
    cur = get_db()[INCIDENTS].find(q).sort("created_at", DESCENDING).limit(limit)
    return [_out(d) for d in cur]


def get_incident(incident_id: str) -> dict[str, Any] | None:
    return _out(get_db()[INCIDENTS].find_one({"_id": ObjectId(incident_id)}))


def claim_open_incident(stale_after_s: int = 300) -> dict[str, Any] | None:
    """Atomically move the oldest claimable incident to `analyzing` and return it (None if none).

    Claimable: `open`, or `analyzing` without any update for `stale_after_s` seconds (its
    analyzer died between claiming and saving the result).
    """
    now = _now()
    doc = get_db()[INCIDENTS].find_one_and_update(
        {
            "$or": [
                {"status": "open"},
                {
                    "status": "analyzing",
                    "updated_at": {"$lt": now - timedelta(seconds=stale_after_s)},
                },
            ]
        },
        {"$set": {"status": "analyzing", "updated_at": now}},
        sort=[("created_at", ASCENDING)],
        return_document=ReturnDocument.AFTER,
    )
    return _out(doc)


def update_incident(incident_id: str, fields: dict[str, Any], actor: str = "system") -> bool:
    """Set `fields` on an incident; every change is recorded in the `audit` collection.

    Replacing the whole `actions` list races with concurrent per-action changes: to change one
    action, use decide_action / claim_approved_action / finish_action instead.
    """
    fields = {**fields, "updated_at": _now()}
    if "actions" in fields:
        fields["actions"] = assign_action_ids(fields["actions"] or [])
    res = get_db()[INCIDENTS].update_one({"_id": ObjectId(incident_id)}, {"$set": fields})
    if res.matched_count == 1:
        audit_event(
            actor,
            "incident.update",
            incident_id,
            {k: v for k, v in fields.items() if k in ("status", "actions")}
            | {"fields": sorted(k for k in fields if k != "updated_at")},
        )
    return res.matched_count == 1


# ----------------------------------------------------------------- actions
# Life cycle of one proposed action (analysis/actions.py), one atomic update per step:
#
#   proposed --decide_action--> approved | rejected                 (operator, dashboard)
#   approved --claim_approved_action--> executing                    (analyzer, exactly once)
#   executing --finish_action--> done | manual | failed              (analyzer, with result)
#
# Each step changes a single array element addressed by its `id`, and only if the element is
# still in the expected state, so concurrent writers can never undo each other's changes.
ACTION_TRANSITIONS: dict[str, frozenset[str]] = {
    "proposed": frozenset({"approved", "rejected"}),
    "approved": frozenset({"executing"}),
    "executing": frozenset({"done", "manual", "failed"}),
}


def new_action_id() -> str:
    return uuid.uuid4().hex[:12]


def assign_action_ids(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give every action without an `id` a new one (existing ids are kept)."""
    return [a if a.get("id") else {**a, "id": new_action_id()} for a in actions]


def transition_action(
    incident_id: str,
    action_id: str,
    from_status: str,
    to_status: str,
    actor: str = "system",
    extra: dict[str, Any] | None = None,
) -> bool:
    """Move one action from `from_status` to `to_status` atomically.

    Returns True if this call changed it; False if the incident or action does not exist or the
    action is no longer in `from_status` (someone else got there first). Raises ValueError for
    a transition that is not in ACTION_TRANSITIONS.
    """
    if to_status not in ACTION_TRANSITIONS.get(from_status, frozenset()):
        raise ValueError(f"action transition {from_status!r} -> {to_status!r} is not allowed")
    now = _now()
    sets: dict[str, Any] = {
        "actions.$.status": to_status,
        "actions.$.updated_at": now,
        "updated_at": now,
    }
    sets |= {f"actions.$.{k}": v for k, v in (extra or {}).items()}
    res = get_db()[INCIDENTS].update_one(
        {
            "_id": ObjectId(incident_id),
            "actions": {"$elemMatch": {"id": action_id, "status": from_status}},
        },
        {"$set": sets},
    )
    changed = res.modified_count == 1
    if changed:
        audit_event(
            actor,
            "action.transition",
            incident_id,
            {"action_id": action_id, "from": from_status, "to": to_status},
        )
    return changed


def decide_action(incident_id: str, action_id: str, decision: str, actor: str) -> bool:
    """Operator approves or rejects a proposed action. True if this call decided it."""
    if decision not in ACTION_TRANSITIONS["proposed"]:
        raise ValueError(f"decision must be 'approved' or 'rejected', not {decision!r}")
    return transition_action(
        incident_id,
        action_id,
        "proposed",
        decision,
        actor,
        {"decided_by": actor, "decided_at": _now()},
    )


def claim_approved_action(
    actor: str = "analyzer", incident_id: str | None = None, attempts: int = 5
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Take one approved action for execution (approved -> executing), oldest incident first.

    Returns (incident, action) or None when nothing is waiting. The state change goes through
    transition_action, so two analyzers can never claim the same action: the loser retries
    with the next approved action. `incident_id` restricts the search to one incident.
    """
    query: dict[str, Any] = {"actions": {"$elemMatch": {"status": "approved"}}}
    if incident_id:
        query["_id"] = ObjectId(incident_id)
    coll = get_db()[INCIDENTS]
    for _ in range(attempts):
        candidates = list(coll.find(query, {"actions": 1}).sort("updated_at", ASCENDING).limit(5))
        if not candidates:
            return None
        for doc in candidates:
            for action in doc.get("actions") or []:
                if action.get("status") != "approved" or not action.get("id"):
                    continue
                inc_id = str(doc["_id"])
                if transition_action(
                    inc_id, action["id"], "approved", "executing", actor, {"claimed_at": _now()}
                ):
                    incident = get_incident(inc_id)
                    claimed = next(a for a in incident["actions"] if a.get("id") == action["id"])
                    return incident, claimed
    return None


def finish_action(
    incident_id: str,
    action_id: str,
    status: str,
    result: str | None = None,
    actor: str = "analyzer",
) -> bool:
    """Record the outcome of an executing action (done, manual or failed)."""
    return transition_action(
        incident_id,
        action_id,
        "executing",
        status,
        actor,
        {"result": result, "finished_at": _now()},
    )


def backfill_action_ids() -> int:
    """Give an id to every stored action that has none (incidents created before ids existed).
    Returns the number of incidents updated; safe to run any number of times."""
    coll = get_db()[INCIDENTS]
    updated = 0
    for doc in coll.find({"actions": {"$elemMatch": {"id": {"$exists": False}}}}, {"actions": 1}):
        res = coll.update_one(
            {"_id": doc["_id"], "actions": doc["actions"]},
            {"$set": {"actions": assign_action_ids(doc["actions"])}},
        )
        updated += res.modified_count
    return updated


# ------------------------------------------------------------------- audit
def audit_event(
    actor: str, action: str, target: str, details: dict[str, Any] | None = None
) -> None:
    """Append-only audit trail (who did what to which object). Never raises."""
    try:
        get_db()[AUDIT].insert_one(
            {
                "time": _now(),
                "actor": actor,
                "action": action,
                "target": target,
                "details": details or {},
            }
        )
    except Exception:  # auditing must never break the caller
        pass


def list_audit(limit: int = 100, target: str | None = None) -> list[dict[str, Any]]:
    q = {"target": target} if target else {}
    return [_out(d) for d in get_db()[AUDIT].find(q).sort("time", DESCENDING).limit(limit)]


# ------------------------------------------------------------- experiments
# One document per fault-injection run (experiments/scenarios.py): ground truth for the
# evaluation of the detector (experiments/evaluation.py).
def insert_experiment(doc: dict[str, Any]) -> str:
    return str(get_db()[EXPERIMENTS].insert_one({**doc, "created_at": _now()}).inserted_id)


def update_experiment(experiment_id: str, fields: dict[str, Any]) -> None:
    get_db()[EXPERIMENTS].update_one({"_id": ObjectId(experiment_id)}, {"$set": fields})


def list_experiments(since: datetime | None = None, until: datetime | None = None) -> list[dict]:
    q: dict[str, Any] = {}
    if since or until:
        q["start"] = {k: v for k, v in (("$gte", since), ("$lt", until)) if v}
    return [_out(d) for d in get_db()[EXPERIMENTS].find(q).sort("start", ASCENDING)]


def incidents_between(since: datetime, until: datetime) -> list[dict[str, Any]]:
    q = {"created_at": {"$gte": since, "$lt": until}}
    return [_out(d) for d in get_db()[INCIDENTS].find(q).sort("created_at", ASCENDING)]
