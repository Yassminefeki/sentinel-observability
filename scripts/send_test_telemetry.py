"""Send synthetic OTLP/JSON telemetry to Kafka to test the data node end to end.

It imitates what the demo's collector sends, for three fake services
(st-frontend -> st-cart -> st-checkout, st-cart uses redis):
- metrics: span_metrics counters + duration histograms (cumulative), every 15 s
- traces:  one trace per round with a cross-service chain, every 5th one with an error
- logs:    one INFO log per round and one ERROR log for each failed trace

Service names start with "st-" so test data is easy to spot and delete.

Run on Nour's PC, through the consumer image (it already has confluent-kafka):
  docker compose -f docker-compose.data.yml run --rm --no-deps \
    -v "$PWD/scripts:/app/scripts:ro" -e KAFKA_BOOTSTRAP_SERVERS=100.66.211.28:9092 \
    --entrypoint python metrics-consumer scripts/send_test_telemetry.py --rounds 8
Using the Tailscale address also tests the EXTERNAL listener that Yesmine's collector uses.

Delete the test data afterwards (same command, with --cleanup instead of --rounds 8; the
consumer environment gives it the database addresses).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import secrets
import time

SERVICES = ["st-frontend", "st-cart", "st-checkout"]
BOUNDS = [2.0, 5.0, 10.0, 25.0, 50.0, 100.0, 250.0, 500.0, 1000.0]
START_NS = str(time.time_ns())


def ns(t: float | None = None) -> str:
    return str(int((time.time() if t is None else t) * 1e9))


def attr(key: str, value) -> dict:
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": str(value)}}


def resource(service: str) -> dict:
    return {
        "attributes": [attr("service.name", service), attr("service.namespace", "sentinel-test")]
    }


class Counters:
    """Cumulative span_metrics state per service, like the real connector."""

    def __init__(self) -> None:
        self.ok = dict.fromkeys(SERVICES, 0)
        self.err = dict.fromkeys(SERVICES, 0)
        self.buckets = {s: [0] * (len(BOUNDS) + 1) for s in SERVICES}
        self.sum = dict.fromkeys(SERVICES, 0.0)

    def observe(self, service: str, n: int, mean_ms: float, error_ratio: float) -> None:
        for _ in range(n):
            d = max(0.5, random.gauss(mean_ms, mean_ms / 4))
            i = next((k for k, b in enumerate(BOUNDS) if d <= b), len(BOUNDS))
            self.buckets[service][i] += 1
            self.sum[service] += d
            if random.random() < error_ratio:
                self.err[service] += 1
            else:
                self.ok[service] += 1


def metrics_payload(c: Counters) -> dict:
    now = ns()
    rms = []
    for s in SERVICES:
        base = [attr("span.name", f"{s} handler"), attr("span.kind", "SPAN_KIND_SERVER")]
        rms.append(
            {
                "resource": resource(s),
                "scopeMetrics": [
                    {
                        "scope": {"name": "spanmetricsconnector"},
                        "metrics": [
                            {
                                "name": "traces.span.metrics.calls",
                                "unit": "1",
                                "sum": {
                                    "aggregationTemporality": 2,
                                    "isMonotonic": True,
                                    "dataPoints": [
                                        {
                                            "attributes": base
                                            + [attr("status.code", "STATUS_CODE_UNSET")],
                                            "startTimeUnixNano": START_NS,
                                            "timeUnixNano": now,
                                            "asInt": str(c.ok[s]),
                                        },
                                        {
                                            "attributes": base
                                            + [attr("status.code", "STATUS_CODE_ERROR")],
                                            "startTimeUnixNano": START_NS,
                                            "timeUnixNano": now,
                                            "asInt": str(c.err[s]),
                                        },
                                    ],
                                },
                            },
                            {
                                "name": "traces.span.metrics.duration",
                                "unit": "ms",
                                "histogram": {
                                    "aggregationTemporality": 2,
                                    "dataPoints": [
                                        {
                                            "attributes": base,
                                            "startTimeUnixNano": START_NS,
                                            "timeUnixNano": now,
                                            "count": str(sum(c.buckets[s])),
                                            "sum": round(c.sum[s], 3),
                                            "bucketCounts": [str(b) for b in c.buckets[s]],
                                            "explicitBounds": BOUNDS,
                                        },
                                    ],
                                },
                            },
                            {
                                "name": "process.cpu.utilization",
                                "unit": "1",
                                "gauge": {
                                    "dataPoints": [
                                        {
                                            "timeUnixNano": now,
                                            "asDouble": round(random.uniform(0.05, 0.4), 3),
                                        }
                                    ]
                                },
                            },
                        ],
                    }
                ],
            }
        )
    return {"resourceMetrics": rms}


def span(trace_id, span_id, parent, name, kind, start, dur_ms, error=False, attrs=None) -> dict:
    return {
        "traceId": trace_id,
        "spanId": span_id,
        "parentSpanId": parent,
        "name": name,
        "kind": kind,
        "startTimeUnixNano": ns(start),
        "endTimeUnixNano": ns(start + dur_ms / 1000),
        "attributes": attrs or [],
        "status": {"code": 2, "message": "checkout failed"} if error else {"code": 0},
    }


def trace_payloads(error: bool) -> tuple[list[dict], str]:
    """Return one ExportTraceServiceRequest per service (children first, like real exporters)."""
    tid = secrets.token_hex(16)
    ids = {
        k: secrets.token_hex(8)
        for k in ("fe_srv", "fe_cli", "cart_srv", "redis", "cart_cli", "co_srv")
    }
    t0 = time.time() - 0.5
    by_service = {
        "st-checkout": [
            span(tid, ids["co_srv"], ids["cart_cli"], "PlaceOrder", 2, t0 + 0.03, 40, error)
        ],
        "st-cart": [
            span(
                tid,
                ids["redis"],
                ids["cart_srv"],
                "HGET",
                3,
                t0 + 0.02,
                1,
                attrs=[attr("db.system", "redis")],
            ),
            span(tid, ids["cart_cli"], ids["cart_srv"], "POST /checkout", 3, t0 + 0.03, 45, error),
            span(
                tid,
                ids["cart_srv"],
                ids["fe_cli"],
                "GetCart",
                2,
                t0 + 0.01,
                80,
                error,
                attrs=[attr("rpc.service", "CartService"), attr("rpc.method", "GetCart")],
            ),
        ],
        "st-frontend": [
            span(tid, ids["fe_cli"], ids["fe_srv"], "GET /api/cart", 3, t0 + 0.005, 90, error),
            span(
                tid,
                ids["fe_srv"],
                "",
                "GET /cart",
                2,
                t0,
                100,
                error,
                attrs=[
                    attr("http.request.method", "GET"),
                    attr("http.route", "/cart"),
                    attr("http.response.status_code", 500 if error else 200),
                ],
            ),
        ],
    }
    payloads = [
        {
            "resourceSpans": [
                {"resource": resource(s), "scopeSpans": [{"scope": {"name": "test"}, "spans": sp}]}
            ]
        }
        for s, sp in by_service.items()
    ]
    return payloads, tid


def log_payload(service: str, level: int, text: str, body: str, trace_id: str = "") -> dict:
    return {
        "resourceLogs": [
            {
                "resource": resource(service),
                "scopeLogs": [
                    {
                        "scope": {"name": "test"},
                        "logRecords": [
                            {
                                "timeUnixNano": ns(),
                                "observedTimeUnixNano": ns(),
                                "severityNumber": level,
                                "severityText": text,
                                "body": {"stringValue": body},
                                "attributes": [attr("test.run", START_NS)],
                                "traceId": trace_id,
                            }
                        ],
                    }
                ],
            }
        ]
    }


def cleanup() -> None:
    """Delete every st-* document, node, key and log from the four databases."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # project root, for storage/
    from storage import elastic, mongodb, neo4j_store, redis_store

    q = {"service": {"$regex": "^st-"}}
    db = mongodb.get_db()
    for coll in (mongodb.SERVICE_KPIS, mongodb.METRIC_WINDOWS, mongodb.SPANS, mongodb.INCIDENTS):
        print(f"mongodb {coll}: {db[coll].delete_many(q).deleted_count} deleted")
    neo4j_store._run("MATCH (s:Service) WHERE s.name STARTS WITH 'st-' DETACH DELETE s")
    neo4j_store._run("MATCH (d:Dependency) WHERE NOT (d)<-[:USES]-() DELETE d")
    print("neo4j: st-* services deleted")
    r = redis_store.get_client()
    keys = list(r.scan_iter("sentinel:kpi:*:st-*"))
    if keys:
        r.delete(*keys)
    for svc in [m for m in r.smembers("sentinel:services") if m.startswith("st-")]:
        r.srem("sentinel:services", svc)
    print(f"redis: {len(keys)} keys deleted")
    res = elastic.get_client().delete_by_query(
        index=elastic.INDEX_PATTERN,
        query={"prefix": {"service": "st-"}},
        ignore_unavailable=True,  # no refresh: the writer role has no `maintenance` privilege
    )
    print(f"elasticsearch: {res.get('deleted', 0)} logs deleted")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=8, help="15 s rounds (8 = 2 minutes)")
    ap.add_argument("--interval", type=float, default=15.0)
    ap.add_argument("--dry-run", action="store_true", help="print payload sizes, do not send")
    ap.add_argument("--cleanup", action="store_true", help="delete all st-* test data and exit")
    args = ap.parse_args()
    if args.cleanup:
        cleanup()
        return

    producer = None
    if not args.dry_run:
        from confluent_kafka import Producer

        bootstrap = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
        producer = Producer({"bootstrap.servers": bootstrap, "compression.type": "lz4"})
        print(f"sending to {bootstrap}")

    sent = {"otel.metrics": 0, "otel.traces": 0, "otel.logs": 0}
    errors: list[str] = []

    def send(topic: str, payload: dict) -> None:
        sent[topic] += 1
        if producer is None:
            return
        producer.produce(
            topic,
            json.dumps(payload).encode(),
            on_delivery=lambda err, _m: err and errors.append(str(err)),
        )
        producer.poll(0)

    c = Counters()
    for r in range(args.rounds):
        c.observe("st-frontend", 40, 90, 0.05)
        c.observe("st-cart", 35, 60, 0.05)
        c.observe("st-checkout", 10, 40, 0.10)
        send("otel.metrics", metrics_payload(c))
        failed = r % 5 == 4
        payloads, tid = trace_payloads(failed)
        for p in payloads:
            send("otel.traces", p)
        send("otel.logs", log_payload("st-frontend", 9, "INFO", f"served /cart round {r}", tid))
        if failed:
            send(
                "otel.logs",
                log_payload(
                    "st-checkout", 17, "ERROR", "Payment request failed. Invalid token.", tid
                ),
            )
        print(f"round {r + 1}/{args.rounds} sent ({'error trace' if failed else 'ok'})", flush=True)
        if r < args.rounds - 1 and not args.dry_run:
            time.sleep(args.interval)

    if producer is not None:
        left = producer.flush(30)
        if left or errors:
            raise SystemExit(f"delivery problems: {left} not delivered, errors: {errors[:3]}")
    print(f"done: {sent}. KPI windows appear in MongoDB about 50 s after the last round.")


if __name__ == "__main__":
    main()
