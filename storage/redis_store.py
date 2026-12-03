"""Redis access: current state of each service, incident deduplication."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

import redis

from common.config import get_settings

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_client() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url, decode_responses=True)


def update_current_metrics(points: list[dict[str, Any]]) -> None:
    # TODO: HSET current:<service> <metric> <value>, with a TTL (see docs/data-model.md).
    log.debug("TODO update current state for %d points", len(points))


def try_acquire_incident_lock(dedup_key: str, ttl_seconds: int = 300,
                              client: redis.Redis | None = None) -> bool:
    """Return True if no incident with this key was raised within `ttl_seconds`.

    Uses SET key value NX EX ttl so only the first detector to see the anomaly wins.
    """
    client = client or get_client()
    return bool(client.set(f"incident:dedup:{dedup_key}", "1", nx=True, ex=ttl_seconds))
