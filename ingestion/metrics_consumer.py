"""otel.metrics -> 30 s windows -> MongoDB (metric_windows, service_kpis)
+ Redis (latest KPIs, series, pub/sub).

Windows stay in memory until they close (window end + grace). A crash can lose the
windows still open (under a minute of metrics); closed windows are upserted, so a
replay after restart does not create duplicates.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime

from common.config import get_settings
from ingestion import kafka_runner
from ingestion.metrics_agg import WindowAggregator
from storage import mongodb, redis_store

log = logging.getLogger("sentinel.metrics")


def main() -> None:
    agg = WindowAggregator(
        window_s=int(os.environ.get("METRICS_WINDOW_S", "30")),
        grace_s=int(os.environ.get("METRICS_GRACE_S", "20")),
    )
    mongodb.ensure_indexes()
    written = {"metric_docs": 0, "kpi_docs": 0}

    def handle(payloads: list[dict]) -> None:
        for p in payloads:
            agg.add_request(p)

    def tick(force: bool) -> dict:
        metric_docs, kpi_docs = agg.pop_closed(datetime.now(UTC), force=force)
        if metric_docs:
            mongodb.upsert_metric_windows(metric_docs)
        if kpi_docs:
            mongodb.upsert_kpis(kpi_docs)
            redis_store.publish_kpis(kpi_docs)
        written["metric_docs"] += len(metric_docs)
        written["kpi_docs"] += len(kpi_docs)
        if kpi_docs:
            log.debug("closed window %s: %d services", kpi_docs[0]["window_start"], len(kpi_docs))
        return {**written, **agg.stats, "open_windows": len(agg.windows), "series": len(agg.prev)}

    kafka_runner.run(
        name="metrics-consumer",
        topic=get_settings().topic_metrics,
        group_id="sentinel-metrics",
        handle=handle,
        tick=tick,
        tick_every_s=5,
        heartbeat=redis_store.heartbeat,
    )


if __name__ == "__main__":
    main()
