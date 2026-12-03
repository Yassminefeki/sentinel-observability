"""Log record flattening for Elasticsearch (pure logic, no I/O)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from ingestion.otlp import any_value, attrs_to_dict, nanos, nanos_to_dt, service_name

INDEX_PREFIX = "sentinel-logs-"


def level_from_severity(number: int, text: str | None) -> str:
    """Map an OTLP severity number to a level.

    Ranges: 1-4 TRACE, 5-8 DEBUG, 9-12 INFO, 13-16 WARN, 17-20 ERROR, 21-24 FATAL.
    """
    if number <= 0:
        t = (text or "").upper()
        for lvl in ("FATAL", "ERROR", "WARN", "INFO", "DEBUG", "TRACE"):
            if t.startswith(lvl) or (lvl == "FATAL" and t == "CRITICAL"):
                return lvl
        return "UNSPECIFIED"
    return ("TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")[min((number - 1) // 4, 5)]


def index_for(ts_iso_date: str) -> str:
    return INDEX_PREFIX + ts_iso_date.replace("-", ".")


def _stringify(v: Any) -> Any:
    """Values of the `flattened` field type must be strings/numbers/bools; nest the rest as JSON."""
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)[:4096]
    return v


def iter_log_docs(payload: dict) -> Iterator[dict]:
    """Yield one Elasticsearch document per log record of an ExportLogsServiceRequest."""
    for rl in payload.get("resourceLogs", []) or []:
        res = attrs_to_dict((rl.get("resource") or {}).get("attributes"))
        service = service_name(res)
        for sl in rl.get("scopeLogs", []) or []:
            scope = (sl.get("scope") or {}).get("name", "")
            for rec in sl.get("logRecords", []) or []:
                ts_ns = nanos(rec.get("timeUnixNano")) or nanos(rec.get("observedTimeUnixNano"))
                ts = nanos_to_dt(ts_ns)
                body = any_value(rec.get("body"))
                if not isinstance(body, str):
                    body = json.dumps(body, default=str) if body is not None else ""
                sev_num = int(rec.get("severityNumber", 0) or 0)
                sev_text = rec.get("severityText") or None
                attrs = attrs_to_dict(rec.get("attributes"))
                yield {
                    "_index": index_for(ts.date().isoformat()),
                    "@timestamp": ts.isoformat(),
                    "service": service,
                    "level": level_from_severity(sev_num, sev_text),
                    "severity_number": sev_num,
                    "severity_text": sev_text,
                    "body": body[:32_000],
                    "trace_id": rec.get("traceId") or None,
                    "span_id": rec.get("spanId") or None,
                    "scope": scope,
                    "attributes": {k: _stringify(v) for k, v in attrs.items()},
                    "resource": {k: _stringify(v) for k, v in res.items()},
                }
