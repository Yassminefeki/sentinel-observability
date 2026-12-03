"""otel.traces -> MongoDB (spans) + Neo4j (service dependency graph)."""

from __future__ import annotations

from typing import Any

from common.config import get_settings, setup_logging
from ingestion.kafka_runner import run_consumer
from storage import mongodb, neo4j_store

log = setup_logging("traces-consumer")


def flatten_spans(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn an OTLP/JSON ExportTraceServiceRequest into flat spans with their service name."""
    spans: list[dict[str, Any]] = []
    for rs in payload.get("resourceSpans", []):
        service = _service_name(rs.get("resource", {}))
        for ss in rs.get("scopeSpans", []):
            for span in ss.get("spans", []):
                spans.append({"service": service, **span})
    return spans


def _service_name(resource: dict[str, Any]) -> str:
    for attr in resource.get("attributes", []):
        if attr.get("key") == "service.name":
            return attr.get("value", {}).get("stringValue", "unknown")
    return "unknown"


def handle(payload: dict[str, Any]) -> None:
    spans = flatten_spans(payload)
    log.info("received %d span(s)", len(spans))
    mongodb.insert_spans(spans)
    neo4j_store.upsert_service_edges(spans)


def main() -> None:
    settings = get_settings()
    run_consumer(settings, settings.topic_traces, "sentinel-traces", handle, log)


if __name__ == "__main__":
    main()
