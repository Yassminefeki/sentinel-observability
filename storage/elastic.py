"""Elasticsearch access: logs in daily indices sentinel-logs-YYYY.MM.DD (1 shard, 0 replicas)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from elasticsearch import Elasticsearch, helpers

from common.config import get_settings

INDEX_PREFIX = "sentinel-logs"
TEMPLATE_NAME = "sentinel-logs"
INDEX_PATTERN = "sentinel-logs-*"

TEMPLATE = {
    "index_patterns": [INDEX_PATTERN],
    "priority": 200,
    "template": {
        "settings": {"number_of_shards": 1, "number_of_replicas": 0, "refresh_interval": "5s"},
        "mappings": {
            "dynamic": "strict",
            "properties": {
                "@timestamp": {"type": "date"},
                "service": {"type": "keyword"},
                "level": {"type": "keyword"},
                "severity_number": {"type": "byte"},
                "severity_text": {"type": "keyword"},
                "body": {
                    "type": "text",
                    "fields": {"raw": {"type": "keyword", "ignore_above": 512}},
                },
                "trace_id": {"type": "keyword"},
                "span_id": {"type": "keyword"},
                "scope": {"type": "keyword"},
                "attributes": {"type": "flattened", "ignore_above": 1024},
                "resource": {"type": "flattened", "ignore_above": 1024},
            },
        },
    },
}


@lru_cache(maxsize=1)
def get_client() -> Elasticsearch:
    """ELASTICSEARCH_USERNAME / ELASTICSEARCH_PASSWORD are used when security is on."""
    user = os.environ.get("ELASTICSEARCH_USERNAME", "")
    password = os.environ.get("ELASTICSEARCH_PASSWORD", "")
    auth = (user, password) if user and password else None
    return Elasticsearch(get_settings().elasticsearch_url, basic_auth=auth, request_timeout=30)


def ensure_template() -> None:
    get_client().indices.put_index_template(name=TEMPLATE_NAME, **TEMPLATE)


def index_logs(docs: list[dict]) -> tuple[int, int]:
    """Index documents carrying their `_index`; returns (ok, failed)."""
    if not docs:
        return 0, 0
    ok, errors = helpers.bulk(
        get_client(), docs, raise_on_error=False, stats_only=False, request_timeout=60
    )
    return ok, len(errors)


def delete_old_indices(retention_days: int) -> list[str]:
    cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).strftime("%Y.%m.%d")
    names = list(get_client().indices.get(index=INDEX_PATTERN, expand_wildcards="open").keys())
    old = [n for n in names if n.removeprefix("sentinel-logs-") < cutoff]
    for n in old:
        get_client().indices.delete(index=n)
    return old


# ------------------------------------------------------------------- reads
def _ms(ms: int | None) -> datetime | None:
    return None if ms is None else datetime.fromtimestamp(ms / 1000, tz=UTC)


def search_logs(
    service: str | None = None,
    since_ms: int | None = None,
    limit: int = 100,
    *,
    until_ms: int | None = None,
    level: str | list[str] | None = None,
    text: str | None = None,
    trace_id: str | None = None,
    errors_first: bool = True,
) -> list[dict[str, Any]]:
    """Logs of `service` since `since_ms` (epoch ms; default: last 15 min), errors first.

    Optional filters: until_ms, level ("ERROR" or a list), full-text `text`, `trace_id`.
    """
    until = _ms(until_ms) or datetime.now(UTC)
    since = _ms(since_ms) or until - timedelta(minutes=15)
    filters: list[dict] = [
        {"range": {"@timestamp": {"gte": since.isoformat(), "lt": until.isoformat()}}}
    ]
    if service:
        filters.append({"term": {"service": service}})
    if level:
        filters.append({"terms": {"level": [level] if isinstance(level, str) else level}})
    if trace_id:
        filters.append({"term": {"trace_id": trace_id}})
    must = [{"match": {"body": text}}] if text else []
    sort = (
        [{"severity_number": "desc"}, {"@timestamp": "desc"}]
        if errors_first
        else [{"@timestamp": "desc"}]
    )
    res = get_client().search(
        index=INDEX_PATTERN,
        size=limit,
        sort=sort,
        query={"bool": {"filter": filters, "must": must}},
        ignore_unavailable=True,
    )
    return [h["_source"] for h in res["hits"]["hits"]]


def error_counts_by_service(since: datetime, until: datetime | None = None) -> dict[str, int]:
    until = until or datetime.now(UTC)
    res = get_client().search(
        index=INDEX_PATTERN,
        size=0,
        ignore_unavailable=True,
        query={
            "bool": {
                "filter": [
                    {"range": {"@timestamp": {"gte": since.isoformat(), "lt": until.isoformat()}}},
                    {"terms": {"level": ["ERROR", "FATAL"]}},
                ]
            }
        },
        aggs={"by_service": {"terms": {"field": "service", "size": 100}}},
    )
    return {b["key"]: b["doc_count"] for b in res["aggregations"]["by_service"]["buckets"]}


def top_error_messages(
    service: str, since: datetime, until: datetime | None = None, n: int = 10
) -> list[dict]:
    until = until or datetime.now(UTC)
    res = get_client().search(
        index=INDEX_PATTERN,
        size=0,
        ignore_unavailable=True,
        query={
            "bool": {
                "filter": [
                    {"range": {"@timestamp": {"gte": since.isoformat(), "lt": until.isoformat()}}},
                    {"term": {"service": service}},
                    {"terms": {"level": ["ERROR", "FATAL"]}},
                ]
            }
        },
        aggs={"messages": {"terms": {"field": "body.raw", "size": n}}},
    )
    return [
        {"message": b["key"], "count": b["doc_count"]}
        for b in res["aggregations"]["messages"]["buckets"]
    ]
