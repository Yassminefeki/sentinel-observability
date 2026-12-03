"""MongoDB access: metric history, spans, incidents."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from pymongo import MongoClient
from pymongo.database import Database

from common.config import get_settings

log = logging.getLogger(__name__)
DB_NAME = "sentinel"


@lru_cache(maxsize=1)
def get_db() -> Database:
    return MongoClient(get_settings().mongodb_uri)[DB_NAME]


def insert_metric_points(points: list[dict[str, Any]]) -> None:
    # TODO: insert into a time-series collection `metrics` (see docs/data-model.md).
    log.debug("TODO insert %d metric points", len(points))


def insert_spans(spans: list[dict[str, Any]]) -> None:
    # TODO: insert into `spans` with indexes on traceId and (service, startTime).
    log.debug("TODO insert %d spans", len(spans))


def insert_incident(incident: dict[str, Any]) -> str:
    # TODO: insert into `incidents` and return the inserted id.
    log.debug("TODO insert incident %s", incident)
    return ""


def list_incidents(limit: int = 50) -> list[dict[str, Any]]:
    # TODO: query `incidents` sorted by creation time.
    return []
