"""End-to-end tests of the data node: Kafka -> consumers -> MongoDB / Redis / Neo4j / ES.

They send synthetic st-* telemetry (scripts/send_test_telemetry.py) to the real Kafka,
wait for the consumers to store it, check every database through the storage helpers,
then delete the st-* data. Run them on the data node before each milestone:

  docker compose -f docker-compose.data.yml run --rm --no-deps -v "$PWD:/app" \\
    -e SENTINEL_INTEGRATION=1 --entrypoint python metrics-consumer -m pytest -q tests/integration

Skipped unless SENTINEL_INTEGRATION=1 (CI has no databases).
"""

from __future__ import annotations

import importlib.util
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("SENTINEL_INTEGRATION") != "1",
    reason="needs the data node (SENTINEL_INTEGRATION=1)",
)

ROOT = Path(__file__).resolve().parents[2]


def _generator():
    spec = importlib.util.spec_from_file_location("st", ROOT / "scripts" / "send_test_telemetry.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def wait_for(what: str, fn: Callable[[], object], timeout: float = 150, every: float = 5):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            last = fn()
            if last:
                return last
        except Exception as exc:  # database warming up: keep trying
            last = exc
        time.sleep(every)
    pytest.fail(f"timed out waiting for {what} (last: {last!r})")


@pytest.fixture(scope="module")
def sent():
    """Send 4 rounds of st-* telemetry (one failing trace), clean up afterwards."""
    from confluent_kafka import Producer

    st = _generator()
    producer = Producer(
        {"bootstrap.servers": os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "kafka:29092")}
    )
    counters = st.Counters()
    trace_ids = []
    for r in range(4):
        counters.observe("st-frontend", 40, 90, 0.05)
        counters.observe("st-cart", 35, 60, 0.05)
        counters.observe("st-checkout", 10, 40, 0.10)
        producer.produce("otel.metrics", json.dumps(st.metrics_payload(counters)).encode())
        payloads, tid = st.trace_payloads(error=(r == 3))
        trace_ids.append(tid)
        for p in payloads:
            producer.produce("otel.traces", json.dumps(p).encode())
        producer.produce(
            "otel.logs",
            json.dumps(
                st.log_payload(
                    "st-checkout",
                    17 if r == 3 else 9,
                    "ERROR" if r == 3 else "INFO",
                    "Payment request failed. Invalid token." if r == 3 else f"round {r}",
                    tid,
                )
            ).encode(),
        )
        producer.flush(10)
        if r < 3:
            time.sleep(15)
    yield {"trace_ids": trace_ids}
    st.cleanup()


def test_spans_stored_with_parent_links(sent):
    from storage import mongodb

    trace = wait_for(
        "spans",
        lambda: (
            len(mongodb.get_trace(sent["trace_ids"][0])) >= 6
            and mongodb.get_trace(sent["trace_ids"][0])
        ),
    )
    by_id = {s["span_id"]: s for s in trace}
    root = [s for s in trace if not s["parent_span_id"]]
    assert len(root) == 1 and root[0]["service"] == "st-frontend"
    assert all(s["parent_span_id"] in by_id for s in trace if s["parent_span_id"])
    errors = wait_for(
        "error spans",
        lambda: [s for s in mongodb.get_trace(sent["trace_ids"][3]) if s["status_code"] == "ERROR"],
    )
    assert errors


def test_service_graph(sent):
    from storage import neo4j_store

    edges = wait_for(
        "graph edges",
        lambda: [e for e in neo4j_store.get_dependency_graph() if e["caller"].startswith("st-")],
    )
    pairs = {(e["caller"], e["callee"]) for e in edges}
    assert {("st-frontend", "st-cart"), ("st-cart", "st-checkout")} <= pairs
    assert [u["service"] for u in neo4j_store.get_upstream("st-checkout")] == [
        "st-cart",
        "st-frontend",
    ]
    assert any(d["name"] == "redis" for d in neo4j_store.get_dependencies("st-cart"))


def test_kpis_in_mongodb_and_redis(sent):
    from storage import mongodb, redis_store

    kpis = wait_for(
        "KPI windows", lambda: mongodb.get_kpi_history("st-frontend", minutes=10), timeout=180
    )
    assert all(k["calls"] > 0 and k["p95_ms"] is not None for k in kpis)
    assert "st-frontend" in redis_store.list_services()
    assert redis_store.get_kpi_series("st-frontend")
    assert set(redis_store.get_heartbeats()) >= {
        "metrics-consumer",
        "traces-consumer",
        "logs-consumer",
    }


def test_logs_searchable(sent):
    from storage import elastic

    hits = wait_for(
        "error log",
        lambda: elastic.search_logs(
            "st-checkout", level="ERROR", since_ms=int((time.time() - 900) * 1000)
        ),
    )
    assert hits[0]["body"].startswith("Payment request failed")
    assert hits[0]["trace_id"] == sent["trace_ids"][3]


def test_incident_lifecycle_and_audit():
    from storage import mongodb

    inc_id = mongodb.insert_incident(
        {"service": "st-cart", "metric": "p95_ms", "value": 1.0, "zscore": 4.0}
    )
    # (claim_open_incident is not called: it could take a real open incident)
    assert mongodb.get_incident(inc_id)["status"] == "open"
    assert mongodb.update_incident(inc_id, {"status": "resolved"}, actor="integration-test")
    assert mongodb.get_incident(inc_id)["status"] == "resolved"
    assert mongodb.list_audit(5, target=inc_id)[0]["actor"] == "integration-test"
    mongodb.get_db()[mongodb.INCIDENTS].delete_one({"service": "st-cart", "metric": "p95_ms"})
