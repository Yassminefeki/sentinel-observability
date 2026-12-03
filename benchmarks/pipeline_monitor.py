"""E6: sample the Sentinel pipeline's health every few seconds while load runs.

Records, per sample: consumer lag of each group (messages not yet consumed), data freshness
(age of the newest span in MongoDB and of the newest closed KPI window) and the consumers'
message counters. Run it on the data node during benchmarks/k6/e6_pipeline.js:

  docker compose -f docker-compose.data.yml run --rm --no-deps \
    -v "$PWD/benchmarks:/app/benchmarks" --entrypoint python metrics-consumer \
    -m benchmarks.pipeline_monitor --minutes 20

Writes benchmarks/results/e6-monitor-<time>.csv; benchmarks/report.py summarises it.
"""

from __future__ import annotations

import argparse
import csv
import os
import time
from datetime import UTC, datetime
from pathlib import Path

GROUPS = {
    "sentinel-metrics": "otel.metrics",
    "sentinel-traces": "otel.traces",
    "sentinel-logs": "otel.logs",
}


def consumer_lag(bootstrap: str) -> dict[str, int]:
    """Total lag (end offset - committed offset) per consumer group."""
    from confluent_kafka import Consumer, TopicPartition

    lags = {}
    for group, topic in GROUPS.items():
        c = Consumer(
            {"bootstrap.servers": bootstrap, "group.id": group, "enable.auto.commit": False}
        )
        try:
            meta = c.list_topics(topic, timeout=10).topics[topic]
            parts = [TopicPartition(topic, p) for p in meta.partitions]
            committed = c.committed(parts, timeout=10)
            lag = 0
            for tp in committed:
                _low, high = c.get_watermark_offsets(tp, timeout=10)
                lag += high - tp.offset if tp.offset >= 0 else high
            lags[group] = lag
        finally:
            c.close()
    return lags


def freshness() -> dict[str, float | None]:
    from storage import mongodb

    db = mongodb.get_db()
    now = datetime.now(UTC)
    span = db.spans.find_one({}, {"start": 1}, sort=[("start", -1)])
    kpi = db.service_kpis.find_one({}, {"window_end": 1}, sort=[("window_end", -1)])
    return {
        "newest_span_age_s": (now - span["start"]).total_seconds() if span else None,
        "newest_kpi_age_s": (now - kpi["window_end"]).total_seconds() if kpi else None,
    }


def heartbeats() -> dict[str, int]:
    from storage import redis_store

    return {
        f"{k}_messages": int(v.get("messages", 0)) for k, v in redis_store.get_heartbeats().items()
    }


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--minutes", type=float, default=20)
    ap.add_argument("--every", type=float, default=5, help="seconds between samples")
    ap.add_argument("--out", default="benchmarks/results")
    a = ap.parse_args(argv)

    bootstrap = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "kafka:29092")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"e6-monitor-{datetime.now(UTC):%Y%m%d-%H%M}.csv"
    end = time.monotonic() + a.minutes * 60
    writer = None
    with open(path, "w", newline="", encoding="utf-8") as f:
        while time.monotonic() < end:
            row: dict = {"time": datetime.now(UTC).isoformat(timespec="seconds")}
            try:
                row |= {f"lag_{g}": v for g, v in consumer_lag(bootstrap).items()}
                row |= freshness()
                row |= heartbeats()
            except Exception as exc:  # keep sampling; record the failure
                row["error"] = f"{type(exc).__name__}: {exc}"[:200]
            if writer is None:
                fields = [
                    "time",
                    *(f"lag_{g}" for g in GROUPS),
                    "newest_span_age_s",
                    "newest_kpi_age_s",
                    "metrics-consumer_messages",
                    "traces-consumer_messages",
                    "logs-consumer_messages",
                    "error",
                ]
                writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
            writer.writerow(row)
            f.flush()
            lags = " ".join(f"{k[4:]}={v}" for k, v in row.items() if k.startswith("lag_"))
            print(
                f"{row['time']} {lags} span_age={row.get('newest_span_age_s')} "
                f"kpi_age={row.get('newest_kpi_age_s')}",
                flush=True,
            )
            time.sleep(a.every)
    print("wrote", path)


if __name__ == "__main__":
    main()
