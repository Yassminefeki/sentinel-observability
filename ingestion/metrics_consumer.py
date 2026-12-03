"""otel.metrics -> MongoDB (history) + Redis (current state)."""

from __future__ import annotations

from typing import Any

from common.config import get_settings, setup_logging
from ingestion.kafka_runner import run_consumer
from storage import mongodb, redis_store

log = setup_logging("metrics-consumer")


def flatten_metrics(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Turn an OTLP/JSON ExportMetricsServiceRequest into flat data points.

    TODO: handle gauge, sum and histogram data points and keep resource/service attributes.
    """
    points: list[dict[str, Any]] = []
    for rm in payload.get("resourceMetrics", []):
        for sm in rm.get("scopeMetrics", []):
            for metric in sm.get("metrics", []):
                points.append({"name": metric.get("name"), "raw": metric})
    return points


def handle(payload: dict[str, Any]) -> None:
    points = flatten_metrics(payload)
    log.info("received %d metric(s)", len(points))
    mongodb.insert_metric_points(points)
    redis_store.update_current_metrics(points)


def main() -> None:
    settings = get_settings()
    run_consumer(settings, settings.topic_metrics, "sentinel-metrics", handle, log)


if __name__ == "__main__":
    main()
