"""Elasticsearch access: log records."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from elasticsearch import Elasticsearch

from common.config import get_settings

log = logging.getLogger(__name__)
INDEX_PREFIX = "sentinel-logs"


@lru_cache(maxsize=1)
def get_client() -> Elasticsearch:
    return Elasticsearch(get_settings().elasticsearch_url)


def index_logs(records: list[dict[str, Any]]) -> None:
    # TODO: bulk index into sentinel-logs-YYYY.MM.DD (see docs/data-model.md).
    log.debug("TODO index %d log records", len(records))


def search_logs(service: str, since_ms: int, limit: int = 100) -> list[dict[str, Any]]:
    # TODO: query logs of `service` since `since_ms`, errors first.
    return []
