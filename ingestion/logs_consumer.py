"""otel.logs -> Elasticsearch."""

from __future__ import annotations

from typing import Any

from common.config import get_settings, setup_logging
from ingestion.kafka_runner import run_consumer
from storage import elastic

log = setup_logging("logs-consumer")


def flatten_logs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn an OTLP/JSON ExportLogsServiceRequest into flat log records."""
    records: list[dict[str, Any]] = []
    for rl in payload.get("resourceLogs", []):
        resource = rl.get("resource", {})
        for sl in rl.get("scopeLogs", []):
            for record in sl.get("logRecords", []):
                records.append({"resource": resource, **record})
    return records


def handle(payload: dict[str, Any]) -> None:
    records = flatten_logs(payload)
    log.info("received %d log record(s)", len(records))
    elastic.index_logs(records)


def main() -> None:
    settings = get_settings()
    run_consumer(settings, settings.topic_logs, "sentinel-logs", handle, log)


if __name__ == "__main__":
    main()
