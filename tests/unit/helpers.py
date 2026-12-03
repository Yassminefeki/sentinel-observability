"""Builders for OTLP/JSON payloads shaped like the collector's Kafka exporter output."""

from __future__ import annotations

from datetime import UTC, datetime

BASE = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)
START_NS = str(int(BASE.timestamp() * 1e9) - 3_600 * 10**9)


def ns(seconds_after_base: float) -> str:
    return str(int((BASE.timestamp() + seconds_after_base) * 1e9))


def attr(key: str, value) -> dict:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": value}}


def resource(service: str) -> dict:
    return {
        "attributes": [
            attr("service.name", service),
            attr("service.namespace", "opentelemetry-demo"),
        ]
    }


def spanmetrics_payload(
    service: str,
    t: float,
    calls_ok: int,
    calls_err: int,
    bounds: list[float],
    buckets: list[int],
    dur_sum: float,
    kind: str = "SPAN_KIND_SERVER",
    start: str = START_NS,
) -> dict:
    """Cumulative span_metrics output for one service at time t (seconds after BASE)."""
    common = [attr("span.name", "oteldemo.CartService/GetCart"), attr("span.kind", kind)]
    return {
        "resourceMetrics": [
            {
                "resource": resource(service),
                "scopeMetrics": [
                    {
                        "scope": {"name": "spanmetricsconnector"},
                        "metrics": [
                            {
                                "name": "traces.span.metrics.calls",
                                "sum": {
                                    "aggregationTemporality": 2,
                                    "isMonotonic": True,
                                    "dataPoints": [
                                        {
                                            "attributes": common
                                            + [attr("status.code", "STATUS_CODE_UNSET")],
                                            "startTimeUnixNano": start,
                                            "timeUnixNano": ns(t),
                                            "asInt": str(calls_ok),
                                        },
                                        {
                                            "attributes": common
                                            + [attr("status.code", "STATUS_CODE_ERROR")],
                                            "startTimeUnixNano": start,
                                            "timeUnixNano": ns(t),
                                            "asInt": str(calls_err),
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
                                            "attributes": common
                                            + [attr("status.code", "STATUS_CODE_UNSET")],
                                            "startTimeUnixNano": start,
                                            "timeUnixNano": ns(t),
                                            "count": str(sum(buckets)),
                                            "sum": dur_sum,
                                            "bucketCounts": [str(b) for b in buckets],
                                            "explicitBounds": bounds,
                                        },
                                    ],
                                },
                            },
                        ],
                    }
                ],
            }
        ]
    }


def gauge_payload(service: str, name: str, t: float, value: float) -> dict:
    return {
        "resourceMetrics": [
            {
                "resource": resource(service),
                "scopeMetrics": [
                    {
                        "metrics": [
                            {
                                "name": name,
                                "unit": "1",
                                "gauge": {
                                    "dataPoints": [{"timeUnixNano": ns(t), "asDouble": value}]
                                },
                            }
                        ]
                    }
                ],
            }
        ]
    }


def span(
    service: str,
    span_id: str,
    parent: str,
    name: str,
    kind: int,
    t: float,
    dur_ms: float,
    status: int = 0,
    attrs: list[dict] | None = None,
    trace_id: str = "4bf92f3577b34da6a3ce929d0e0e4736",
) -> dict:
    return {
        "resourceSpans": [
            {
                "resource": resource(service),
                "scopeSpans": [
                    {
                        "scope": {"name": "test"},
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": span_id,
                                "parentSpanId": parent,
                                "name": name,
                                "kind": kind,
                                "startTimeUnixNano": ns(t),
                                "endTimeUnixNano": ns(t + dur_ms / 1000),
                                "attributes": attrs or [],
                                "status": {
                                    "code": status,
                                    "message": "boom" if status == 2 else "",
                                },
                            }
                        ],
                    }
                ],
            }
        ]
    }
