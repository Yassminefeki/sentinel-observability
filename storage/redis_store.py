"""Redis access: latest KPIs per service, a short KPI series for the detector,
ingestion heartbeats, incident deduplication.

Keys (all bounded, Redis runs with maxmemory 256mb and noeviction):
  sentinel:services                  set of service names
  sentinel:kpi:latest:<service>      hash, last closed window            (expires after 1 day)
  sentinel:kpi:series:<service>      list of JSON KPI docs, newest first (last 240 windows = 2 h)
  sentinel:heartbeat:<consumer>      JSON stats of a consumer            (expires after 120 s)
  incident:dedup:<service>:<metric>  dedup lock of the detector           (SET NX EX)
Channel:
  sentinel:kpi                       one JSON message per closed KPI window
"""

from __future__ import annotations

import json
from datetime import datetime
from functools import lru_cache

import redis

from common.config import get_settings

SERIES_LEN = 240
CHANNEL = "sentinel:kpi"


@lru_cache(maxsize=1)
def get_client() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url, decode_responses=True, socket_timeout=10)


def _json(doc: dict) -> str:
    return json.dumps(doc, default=lambda v: v.isoformat() if isinstance(v, datetime) else str(v))


def publish_kpis(docs: list[dict]) -> None:
    if not docs:
        return
    p = get_client().pipeline(transaction=False)
    for d in docs:
        s = d["service"]
        payload = _json(d)
        flat = {
            k: ("" if v is None else (v.isoformat() if isinstance(v, datetime) else v))
            for k, v in d.items()
        }
        p.sadd("sentinel:services", s)
        p.hset(f"sentinel:kpi:latest:{s}", mapping=flat)
        p.expire(f"sentinel:kpi:latest:{s}", 86400)
        p.lpush(f"sentinel:kpi:series:{s}", payload)
        p.ltrim(f"sentinel:kpi:series:{s}", 0, SERIES_LEN - 1)
        p.expire(f"sentinel:kpi:series:{s}", 86400)
        p.publish(CHANNEL, payload)
    p.execute()


def heartbeat(consumer: str, stats: dict) -> None:
    get_client().set(f"sentinel:heartbeat:{consumer}", _json(stats), ex=120)


# ------------------------------------------------------------------- reads
def list_services() -> list[str]:
    return sorted(get_client().smembers("sentinel:services"))


def get_latest_kpi(service: str) -> dict:
    return get_client().hgetall(f"sentinel:kpi:latest:{service}")


def get_kpi_series(service: str, n: int = 120) -> list[dict]:
    """Last n KPI windows, oldest first."""
    raw = get_client().lrange(f"sentinel:kpi:series:{service}", 0, n - 1)
    return [json.loads(x) for x in reversed(raw)]


def get_heartbeats() -> dict[str, dict]:
    c = get_client()
    keys = sorted(c.scan_iter("sentinel:heartbeat:*"))
    values = c.mget(keys) if keys else []
    return {k.rsplit(":", 1)[-1]: json.loads(v) for k, v in zip(keys, values, strict=False) if v}


def try_acquire_incident_lock(
    dedup_key: str, ttl_seconds: int = 300, client: redis.Redis | None = None
) -> bool:
    """Return True if no incident with this key was raised within `ttl_seconds`.

    Uses SET key value NX EX ttl so only the first detector to see the anomaly wins.
    """
    client = client or get_client()
    return bool(client.set(f"incident:dedup:{dedup_key}", "1", nx=True, ex=ttl_seconds))
