"""otel.traces -> MongoDB (spans, TTL) + Neo4j (service graph, flushed every 10 s)."""

from __future__ import annotations

import os
import time

from common.config import get_settings
from ingestion import kafka_runner
from ingestion.spans import ServiceGraph, iter_spans
from storage import mongodb, redis_store
from storage import neo4j_store as graph_store


def main() -> None:
    mongodb.ensure_indexes()
    graph_store.ensure_schema()
    graph = ServiceGraph(
        cache_size=int(os.environ.get("SPAN_CACHE_SIZE", "100000")),
        pending_ttl_s=float(os.environ.get("SPAN_PENDING_TTL_S", "60")),
    )
    store_spans = os.environ.get("STORE_SPANS", "true").lower() == "true"
    counters = {"spans": 0, "spans_inserted": 0, "edges_written": 0}

    def handle(payloads: list[dict]) -> None:
        docs = []
        now = time.time()
        for p in payloads:
            for span in iter_spans(p):
                graph.add(span, now)
                docs.append(span)
        counters["spans"] += len(docs)
        if store_spans and docs:
            counters["spans_inserted"] += mongodb.insert_spans(docs)

    def tick(force: bool) -> dict:
        graph.expire_pending()
        services, edges, deps = graph.drain()
        graph_store.write_graph(services, edges, deps)
        counters["edges_written"] += len(edges)
        return {
            **counters,
            "pending_parents": len(graph.pending),
            "dropped_pending": graph.dropped_pending,
        }

    kafka_runner.run(
        name="traces-consumer",
        topic=get_settings().topic_traces,
        group_id="sentinel-traces",
        handle=handle,
        tick=tick,
        tick_every_s=10,
        heartbeat=redis_store.heartbeat,
        batch_size=200,
    )


if __name__ == "__main__":
    main()
