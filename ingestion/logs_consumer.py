"""otel.logs -> Elasticsearch (daily indices sentinel-logs-YYYY.MM.DD)."""

from __future__ import annotations

import logging
import os
import time

from common.config import get_settings
from ingestion import kafka_runner
from ingestion.logs import iter_log_docs
from storage import elastic, redis_store

log = logging.getLogger("sentinel.logs")


def main() -> None:
    retention_days = int(os.environ.get("LOG_RETENTION_DAYS", "3"))
    elastic.ensure_template()
    counters = {"logs": 0, "indexed": 0, "failed": 0}
    last_cleanup = [0.0]

    def handle(payloads: list[dict]) -> None:
        docs = [d for p in payloads for d in iter_log_docs(p)]
        if not docs:
            return
        ok, failed = elastic.index_logs(docs)
        counters["logs"] += len(docs)
        counters["indexed"] += ok
        counters["failed"] += failed
        if failed:
            log.warning("%d log documents rejected by Elasticsearch", failed)

    def tick(force: bool) -> dict:
        if not force and time.time() - last_cleanup[0] > 3600:
            removed = elastic.delete_old_indices(retention_days)
            if removed:
                log.info("deleted old indices %s", removed)
            last_cleanup[0] = time.time()
        return dict(counters)

    kafka_runner.run(
        name="logs-consumer",
        topic=get_settings().topic_logs,
        group_id="sentinel-logs",
        handle=handle,
        tick=tick,
        tick_every_s=30,
        heartbeat=redis_store.heartbeat,
    )


if __name__ == "__main__":
    main()
