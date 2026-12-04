"""Status of each pipeline stage for the Overview strip.

Prefers Nour's storage.status.pipeline_status() once it is merged; until then the dashboard
reads the same signals itself (read-only): consumer heartbeats and newest documents in each
database. Every stage is a dict:
    {"key", "label", "state" (ok/late/down), "age_s", "number", "unit", "detail"}
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from dashboard import view

STAGES: list[tuple[str, str]] = [
    ("demo", "Demo shop"),
    ("collector", "Collector"),
    ("kafka", "Kafka"),
    ("consumers", "Consumers"),
    ("mongodb", "MongoDB"),
    ("redis", "Redis"),
    ("neo4j", "Neo4j"),
    ("elasticsearch", "Elasticsearch"),
    ("detector", "Detector"),
    ("analyzer", "Analyzer"),
    ("actions", "Actions"),
]
WHAT = {
    "demo": "the online shop being watched; its services send traces, metrics and logs",
    "collector": "OpenTelemetry Collector: gathers the telemetry and forwards it to Kafka",
    "kafka": "message queue on Nour's PC: one topic each for traces, metrics and logs",
    "consumers": "three Python programs that read Kafka and write to the databases",
    "mongodb": "documents: spans, 30-second KPIs, incidents, audit trail",
    "redis": "fast cache: latest KPIs per service, the live series the detector reads",
    "neo4j": "graph: which service calls which, and what each uses",
    "elasticsearch": "full-text search over the logs",
    "detector": "scores every new 30-second window against the last hour",
    "analyzer": "gathers evidence from the four databases and asks the AI for a report",
    "actions": "fixes proposed to the operator, then executed and audited",
}


def _age(when: Any, now: datetime) -> float | None:
    dt = view._as_dt(when)
    return None if dt is None else (now - dt).total_seconds()


def _stage(key: str, state: str, age_s: float | None, number: Any, unit: str, detail: str = ""):
    label = dict(STAGES)[key]
    return {
        "key": key,
        "label": label,
        "state": state,
        "age_s": age_s,
        "number": number,
        "unit": unit,
        "detail": detail or WHAT.get(key, ""),
    }


def _try(fn: Callable[[], Any], default: Any = None) -> Any:
    try:
        return fn()
    except Exception:
        return default


def from_signals(signals: dict[str, Any], now: datetime | None = None) -> list[dict[str, Any]]:
    """Build the stages from raw signals (pure, unit tested).

    signals: heartbeats {consumer: stats}, newest_kpi (time), services (int),
    mongo_docs, newest_span, redis_keys, newest_redis_kpi, neo4j_nodes, newest_edge,
    es_logs, newest_log, watched (int), last_incident, open_unanalysed (list of created_at),
    last_report, pending_actions (int), last_transition.
    A value of None means the source could not be read.
    """
    now = now or datetime.now(UTC)
    hb = signals.get("heartbeats") or {}
    now_s = now.timestamp()
    consumers = ("metrics-consumer", "traces-consumer", "logs-consumer")
    states = {c: view.consumer_state(hb.get(c), now_s) for c in consumers}
    hb_ages = [now_s - float((hb.get(c) or {}).get("time", 0)) for c in consumers if hb.get(c)]
    newest_hb = min(hb_ages) if hb_ages else None
    up = sum(1 for s in states.values() if s == "up")
    messages = sum(int((hb.get(c) or {}).get("messages", 0)) for c in consumers)
    kpi_age = _age(signals.get("newest_kpi"), now)
    span_age = _age(signals.get("newest_span"), now)
    # The demo, collector and Kafka have no probe of their own: fresh data at the end of
    # the chain is the proof they work.
    chain_age = min((a for a in (kpi_age, span_age) if a is not None), default=None)
    stages = [
        _stage(
            "demo", view.stage_state(kpi_age, 90, 300), kpi_age, signals.get("services"), "services"
        ),
        _stage(
            "collector",
            view.stage_state(span_age, 60, 300),
            span_age,
            signals.get("spans_per_min"),
            "spans/min",
        ),
        _stage(
            "kafka",
            view.stage_state(chain_age if up else None, 90, 300),
            newest_hb,
            messages,
            "messages read",
        ),
        _stage(
            "consumers",
            "ok" if up == 3 else ("down" if up == 0 else "late"),
            newest_hb,
            f"{up}/3",
            "up",
            ", ".join(f"{c.split('-')[0]} {s}" for c, s in states.items()),
        ),
        _stage(
            "mongodb",
            view.stage_state(span_age, 60, 300),
            span_age,
            signals.get("mongo_docs"),
            "documents",
        ),
        _stage(
            "redis",
            view.stage_state(_age(signals.get("newest_redis_kpi"), now), 90, 300),
            _age(signals.get("newest_redis_kpi"), now),
            signals.get("redis_keys"),
            "keys",
        ),
        _stage(
            "neo4j",
            view.stage_state(_age(signals.get("newest_edge"), now), 120, 600),
            _age(signals.get("newest_edge"), now),
            signals.get("neo4j_nodes"),
            "nodes",
        ),
        _stage(
            "elasticsearch",
            view.stage_state(_age(signals.get("newest_log"), now), 90, 300),
            _age(signals.get("newest_log"), now),
            signals.get("es_logs"),
            "logs",
        ),
    ]
    # Detector: no heartbeat of its own; it works as long as its input (Redis) is fresh.
    redis_state = stages[5]["state"]
    stages.append(
        _stage(
            "detector",
            redis_state,
            _age(signals.get("last_incident"), now),
            signals.get("watched"),
            "services watched",
            WHAT["detector"] + "; age = last incident raised",
        )
    )
    backlog = [_age(t, now) for t in signals.get("open_unanalysed") or []]
    waiting = max((a for a in backlog if a is not None), default=0)
    stages.append(
        _stage(
            "analyzer",
            "ok" if waiting <= 120 else ("late" if waiting <= 600 else "down"),
            _age(signals.get("last_report"), now),
            len(backlog),
            "waiting for analysis",
            WHAT["analyzer"] + "; age = last report written",
        )
    )
    stages.append(
        _stage(
            "actions",
            "ok" if signals.get("pending_actions") is not None else "down",
            _age(signals.get("last_transition"), now),
            signals.get("pending_actions"),
            "awaiting an operator",
            WHAT["actions"] + "; age = last decision or execution",
        )
    )
    return stages


def _signals() -> dict[str, Any]:
    from detection.detector import EXCLUDED_SERVICES
    from storage import elastic, mongodb, neo4j_store, redis_store

    s: dict[str, Any] = {}
    s["heartbeats"] = _try(redis_store.get_heartbeats, {})
    latest = _try(mongodb.get_latest_kpis, []) or []
    s["services"] = len(latest) if latest else None
    ends = [k.get("window_end") for k in latest if k.get("window_end")]
    s["newest_kpi"] = max(ends, default=None)
    db = _try(mongodb.get_db)
    if db is not None:

        def newest(coll: str):
            doc = db[coll].find_one(sort=[("_id", -1)], projection={"_id": 1})
            return doc["_id"].generation_time if doc else None

        s["newest_span"] = _try(lambda: newest(mongodb.SPANS))
        s["mongo_docs"] = _try(
            lambda: sum(
                db[c].estimated_document_count()
                for c in (mongodb.SPANS, mongodb.SERVICE_KPIS, mongodb.METRIC_WINDOWS)
            )
        )
        since = datetime.fromtimestamp(time.time() - 60, UTC)
        s["spans_per_min"] = _try(
            lambda: db[mongodb.SPANS].count_documents(
                {"_id": {"$gte": _oid_at(since)}}, maxTimeMS=2000
            )
        )
        s["open_unanalysed"] = _try(
            lambda: [
                d["created_at"]
                for d in db[mongodb.INCIDENTS].find(
                    {"status": {"$in": ["open", "analyzing"]}}, {"created_at": 1}
                )
            ],
            [],
        )
        s["last_incident"] = _try(
            lambda: (db[mongodb.INCIDENTS].find_one(sort=[("created_at", -1)]) or {}).get(
                "created_at"
            )
        )
        s["last_report"] = _try(
            lambda: (
                db[mongodb.INCIDENTS].find_one(
                    {"report": {"$exists": True}}, sort=[("updated_at", -1)]
                )
                or {}
            ).get("updated_at")
        )
        s["last_transition"] = _try(
            lambda: (
                db[mongodb.AUDIT].find_one({"action": "action.transition"}, sort=[("time", -1)])
                or {}
            ).get("time")
        )
        s["pending_actions"] = _try(
            lambda: view.pending_operator_actions(
                list(
                    db[mongodb.INCIDENTS].find(
                        {"status": {"$ne": "resolved"}}, {"status": 1, "actions": 1}
                    )
                )
            )
        )
    client = _try(redis_store.get_client)
    if client is not None:
        s["redis_keys"] = _try(client.dbsize)
        names = _try(redis_store.list_services, []) or []
        s["watched"] = len([n for n in names if n not in EXCLUDED_SERVICES]) if names else None

        def newest_series_ends() -> list:
            pipe = client.pipeline(transaction=False)
            for name in names:
                pipe.lindex(f"sentinel:kpi:series:{name}", 0)  # newest window first
            return [json.loads(x).get("window_end") for x in pipe.execute() if x]

        ends = [view._as_dt(e) for e in _try(newest_series_ends, []) or []]
        s["newest_redis_kpi"] = max((e for e in ends if e), default=None)

    def neo() -> tuple[int, Any]:
        with neo4j_store.get_driver().session() as session:
            nodes = session.run("MATCH (n) RETURN count(n) AS n").single()["n"]
            last = session.run(
                "MATCH ()-[r]->() WHERE r.last_seen IS NOT NULL RETURN max(r.last_seen) AS t"
            ).single()["t"]
        return nodes, last.to_native() if hasattr(last, "to_native") else last

    nodes, last_edge = _try(neo, (None, None))
    s["neo4j_nodes"], s["newest_edge"] = nodes, last_edge

    def es() -> tuple[int, Any]:
        client = elastic.get_client()
        count = client.count(index=elastic.INDEX_PATTERN)["count"]
        hit = client.search(
            index=elastic.INDEX_PATTERN,
            size=1,
            sort=[{"@timestamp": "desc"}],
            source=["@timestamp"],
        )["hits"]["hits"]
        return count, hit[0]["_source"]["@timestamp"] if hit else None

    s["es_logs"], s["newest_log"] = _try(es, (None, None))
    return s


def _oid_at(when: datetime):
    from bson import ObjectId

    return ObjectId.from_datetime(when)


def _normalise(raw: Any) -> list[dict[str, Any]] | None:
    """Map Nour's pipeline_status() output onto the stage dicts (lenient on key names)."""
    rows = list(raw.values()) if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return None
    out = []
    for r in rows:
        if not isinstance(r, dict):
            return None
        key = str(r.get("key") or r.get("stage") or r.get("name") or "").lower()
        if key not in dict(STAGES):
            continue
        state = str(r.get("state") or r.get("status") or "unknown").lower()
        state = {"up": "ok", "stale": "late", "error": "down", "warning": "late"}.get(state, state)
        when = r.get("last_update") or r.get("updated") or r.get("time")
        age = r.get("age_s")
        if age is None and when is not None:
            age = _age(when, datetime.now(UTC))
        out.append(
            _stage(
                key,
                state if state in ("ok", "late", "down") else "unknown",
                age,
                r.get("number", r.get("count", r.get("value"))),
                str(r.get("unit") or ""),
                str(r.get("detail") or ""),
            )
        )
    return out or None


def pipeline_status() -> tuple[list[dict[str, Any]], str]:
    """(stages, source): Nour's storage.status when available, else the dashboard's own."""
    try:
        from storage import status  # Nour's PR; not merged yet on some branches
    except ImportError:
        status = None
    if status is not None and hasattr(status, "pipeline_status"):
        theirs = _try(lambda: _normalise(status.pipeline_status()))
        if theirs:
            mine = {s["key"]: s for s in from_signals(_signals())}
            mine.update({s["key"]: s for s in theirs})
            return [mine[k] for k, _ in STAGES if k in mine], "storage.status"
    return from_signals(_signals()), "dashboard"
