"""Z-score detector: reads recent metrics, raises deduplicated incidents."""

from __future__ import annotations

import time

from common.config import setup_logging
from detection.statistical_methods import DEFAULT_THRESHOLD, zscore
from storage import mongodb, redis_store

log = setup_logging("detector")
POLL_INTERVAL_S = 15
DEDUP_TTL_S = 300


def fetch_series() -> dict[tuple[str, str], tuple[float, list[float]]]:
    """Return {(service, metric): (latest_value, history)}.

    TODO: read history from MongoDB and latest values from Redis.
    """
    return {}


def run_once() -> int:
    raised = 0
    for (service, metric), (value, history) in fetch_series().items():
        z = zscore(value, history)
        if z is None or abs(z) < DEFAULT_THRESHOLD:
            continue
        if not redis_store.try_acquire_incident_lock(f"{service}:{metric}", DEDUP_TTL_S):
            log.debug("duplicate anomaly for %s/%s suppressed", service, metric)
            continue
        mongodb.insert_incident(
            {"service": service, "metric": metric, "value": value, "zscore": z, "status": "open"}
        )
        log.warning("incident: %s/%s value=%s z=%.2f", service, metric, value, z)
        raised += 1
    return raised


def main() -> None:
    log.info("detector started (interval %ss)", POLL_INTERVAL_S)
    while True:
        try:
            run_once()
        except Exception:
            log.exception("detection cycle failed")
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
