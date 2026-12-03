"""Helpers for OTLP/JSON payloads written by the collector's Kafka exporter (encoding: otlp_json).

OTLP/JSON rules that matter here:
- keys are lowerCamelCase (resourceMetrics, timeUnixNano, ...);
- 64-bit integers (timestamps, counts, asInt, intValue) are encoded as strings;
- traceId / spanId are lowercase hex strings ("" when absent);
- enums (span kind, status code) are integers.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

SPAN_KINDS = {
    0: "UNSPECIFIED",
    1: "INTERNAL",
    2: "SERVER",
    3: "CLIENT",
    4: "PRODUCER",
    5: "CONSUMER",
}
STATUS_CODES = {0: "UNSET", 1: "OK", 2: "ERROR"}


def any_value(v: dict | None) -> Any:
    """Convert an OTLP AnyValue to a plain Python value."""
    if not v:
        return None
    if "stringValue" in v:
        return v["stringValue"]
    if "intValue" in v:
        return int(v["intValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "boolValue" in v:
        return bool(v["boolValue"])
    if "arrayValue" in v:
        return [any_value(x) for x in v["arrayValue"].get("values", [])]
    if "kvlistValue" in v:
        return attrs_to_dict(v["kvlistValue"].get("values", []))
    if "bytesValue" in v:
        return v["bytesValue"]  # base64 string, kept as is
    return None


def attrs_to_dict(attrs: list[dict] | None) -> dict[str, Any]:
    return {a["key"]: any_value(a.get("value")) for a in (attrs or []) if "key" in a}


def nanos(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def nanos_to_dt(ns: Any) -> datetime:
    return datetime.fromtimestamp(nanos(ns) / 1e9, tz=UTC)


def service_name(resource_attrs: dict[str, Any]) -> str:
    return str(resource_attrs.get("service.name") or "unknown")


def span_kind(value: Any) -> str:
    if isinstance(value, str):  # tolerate "SPAN_KIND_SERVER" style
        return value.replace("SPAN_KIND_", "")
    return SPAN_KINDS.get(int(value or 0), "UNSPECIFIED")


def status_code(value: Any) -> str:
    if isinstance(value, str):
        return value.replace("STATUS_CODE_", "")
    return STATUS_CODES.get(int(value or 0), "UNSET")


def decode(raw: bytes | str) -> dict | None:
    """Decode one Kafka message value; returns None for anything that is not a JSON object."""
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def jsonable(value: Any) -> Any:
    """Make attribute values safe for BSON/JSON (no huge ints, no odd types)."""
    if isinstance(value, dict):
        # MongoDB rejects field names starting with "$"; dotted names are allowed (5.0+)
        return {
            ("_" + str(k)) if str(k).startswith("$") else str(k): jsonable(x)
            for k, x in value.items()
        }
    if isinstance(value, list):
        return [jsonable(x) for x in value]
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > 2**63 - 1:
        return str(value)
    return value
