"""Collect evidence for an incident from the four databases and turn it into a prompt.

Every source is optional: if one database is down or slow, its section records the error
and the analysis continues with the rest.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from analysis.trust import summary as trust_summary
from storage import elastic, mongodb, neo4j_store

log = logging.getLogger(__name__)

LOOKBACK = timedelta(minutes=15)
# Groq's free plan allows 8K tokens per minute: keep the prompt around 3-4K tokens.
MAX_SECTION_CHARS = 2500
MAX_PROMPT_CHARS = 14000


def _when(incident: dict[str, Any]) -> datetime:
    for key in ("window_end", "created_at"):
        value = incident.get(key)
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=UTC)
        if isinstance(value, str):
            return datetime.fromisoformat(value)
    return datetime.now(UTC)


def _safe(name: str, fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except Exception as exc:  # one database down must not stop the analysis
        log.warning("evidence %s unavailable: %s", name, exc)
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def _kpi_rows(docs: list[dict]) -> list[dict]:
    return [
        {
            "t": str(d.get("window_start"))[11:19],
            "calls": d.get("calls"),
            "err_rate": round(d.get("error_rate") or 0, 3),
            "p95_ms": None if d.get("p95_ms") is None else round(d["p95_ms"], 1),
        }
        for d in docs
    ]


def _span_rows(docs: list[dict]) -> list[dict]:
    return [
        {
            "name": d.get("name"),
            "ms": round(d.get("duration_ms") or 0, 1),
            "status": d.get("status_code"),
            "msg": (d.get("status_message") or "")[:160],
            "peer": d.get("peer_service") or d.get("rpc_service") or d.get("db_system"),
            "trace": d.get("trace_id"),
        }
        for d in docs
    ]


def _log_rows(docs: list[dict]) -> list[dict]:
    return [
        {
            "t": str(d.get("@timestamp"))[11:19],
            "level": d.get("level"),
            "body": str(d.get("body") or "")[:200],
        }
        for d in docs
    ]


def build_evidence(incident: dict[str, Any]) -> dict[str, Any]:
    service = incident.get("service", "unknown")
    until = _when(incident)
    since = until - LOOKBACK
    since_ms, until_ms = int(since.timestamp() * 1000), int(until.timestamp() * 1000)
    return {
        "incident": {
            k: incident.get(k)
            for k in ("service", "metric", "value", "zscore", "baseline_mean", "baseline_sigma")
        }
        | {"window_end": until.isoformat()},
        "kpi_history": _safe(
            "kpi_history",
            lambda: _kpi_rows(mongodb.get_kpi_history(service, minutes=30, until=until))[-30:],
        ),
        "neighbours": _safe("neighbours", lambda: neo4j_store.get_neighbours(service)),
        "upstream_impact": _safe("upstream", lambda: neo4j_store.get_upstream(service, 3)),
        "dependencies": _safe("dependencies", lambda: neo4j_store.get_dependencies(service)),
        "error_spans": _safe(
            "error_spans",
            lambda: _span_rows(mongodb.get_error_spans(service, since, until, limit=10)),
        ),
        "slowest_spans": _safe(
            "slowest_spans",
            lambda: _span_rows(mongodb.get_slowest_spans(service, since, until, limit=5)),
        ),
        "top_error_logs": _safe(
            "top_error_logs", lambda: elastic.top_error_messages(service, since, until, n=5)
        ),
        "recent_logs": _safe(
            "recent_logs",
            lambda: _log_rows(
                elastic.search_logs(
                    service, since_ms, 15, until_ms=until_ms, level=["ERROR", "FATAL", "WARN"]
                )
            ),
        ),
    }


def _section(title: str, data: Any) -> str:
    text = json.dumps(data, default=str, separators=(",", ":"))
    if len(text) > MAX_SECTION_CHARS:
        text = text[:MAX_SECTION_CHARS] + "...(truncated)"
    return f"## {title}\n{text}\n"


def evidence_to_prompt(evidence: dict[str, Any]) -> str:
    inc = evidence["incident"]
    header = (
        "You are an SRE assistant for a microservices shop (OpenTelemetry Demo).\n"
        f"An anomaly was detected on service '{inc.get('service')}': metric {inc.get('metric')} "
        f"= {inc.get('value')} (baseline mean {inc.get('baseline_mean')}, z={inc.get('zscore')}) "
        f"in the 30 s window ending {inc.get('window_end')}.\n"
        "Using ONLY the evidence below, write a short incident report in Markdown with the "
        "sections: Summary, Probable root cause (say how confident you are), Impact "
        "(which upstream services are affected), Recommended actions (most urgent first). "
        "Say explicitly when evidence is missing.\n"
    )
    if evidence.get("trust"):
        header += (
            f"Observability trust score of this evidence: {trust_summary(evidence['trust'])}. "
            "Lower your confidence accordingly when it is not high.\n"
        )
    header += "\n"
    body = "".join(
        _section(title, evidence.get(key))
        for key, title in (
            ("kpi_history", "KPI history of the service (30 s windows, oldest first)"),
            ("error_spans", "Recent error spans"),
            ("slowest_spans", "Slowest recent spans"),
            ("top_error_logs", "Most frequent error log messages"),
            ("recent_logs", "Recent warning/error logs"),
            ("neighbours", "Direct callers and callees (Neo4j)"),
            ("upstream_impact", "Upstream services that depend on it"),
            ("dependencies", "Databases and messaging it uses"),
        )
    )
    return (header + body)[:MAX_PROMPT_CHARS]
