"""Collect evidence for an incident from the four databases."""

from __future__ import annotations

from typing import Any

from storage import elastic, mongodb, neo4j_store


def build_evidence(incident: dict[str, Any]) -> dict[str, Any]:
    """Return a dict of evidence used to prompt the LLM.

    TODO: metric window from MongoDB, current state from Redis, neighbours from Neo4j,
    error logs from Elasticsearch.
    """
    service = incident.get("service", "unknown")
    return {
        "incident": incident,
        "recent_incidents": mongodb.list_incidents(limit=10),
        "dependencies": neo4j_store.get_dependency_graph(),
        "logs": elastic.search_logs(service, since_ms=0, limit=20),
    }


def evidence_to_prompt(evidence: dict[str, Any]) -> str:
    inc = evidence["incident"]
    return (
        "You are an SRE assistant. Write a short incident report with probable root cause "
        "and recommended actions.\n"
        f"Service: {inc.get('service')}\nMetric: {inc.get('metric')}\n"
        f"Value: {inc.get('value')} (z={inc.get('zscore')})\n"
        f"Dependencies: {evidence['dependencies']}\n"
        f"Recent logs: {evidence['logs']}\n"
    )
