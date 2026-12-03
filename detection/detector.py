"""Z-score detector on the per-service KPI windows written by the metrics consumer.

Input: `sentinel:kpi:series:<service>` in Redis (last 2 h of 30 s windows, see
docs/data-model.md). Each new window of each service is scored once against the windows
before it; anomalies become incidents in MongoDB, deduplicated with Redis SET NX EX.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from common.config import setup_logging
from detection.statistical_methods import DEFAULT_THRESHOLD, baseline
from storage import mongodb, redis_store

log = setup_logging("detector")

POLL_INTERVAL_S = 15
DEDUP_TTL_S = 300
WINDOW_S = 30
HISTORY_WINDOWS = 120  # 1 h of baseline
MIN_SAMPLES = 20  # 10 min warm-up per service
MAX_WINDOW_AGE_S = 120  # ignore a service whose newest window is older than this


@dataclass(frozen=True)
class MetricRule:
    """How one KPI is scored.

    direction: "up" (only increases are anomalies) or "both".
    min_sigma: noise floor in the metric's unit, so a flat baseline does not turn a tiny
      change into a huge z-score.
    min_value: for "up" metrics, the value must also reach this level (avoids incidents on
      e.g. a 1 % error rate after a perfectly clean hour).
    min_calls: the window needs at least this many calls to be trusted.
    """

    direction: str
    min_sigma: float
    min_value: float = 0.0
    min_calls: float = 5


RULES: dict[str, MetricRule] = {
    "error_rate": MetricRule("up", min_sigma=0.02, min_value=0.05, min_calls=5),
    "p95_ms": MetricRule("up", min_sigma=5.0, min_value=0.0, min_calls=5),
    "request_rate": MetricRule("both", min_sigma=0.2, min_value=0.0, min_calls=0),
}


@dataclass(frozen=True)
class Anomaly:
    service: str
    metric: str
    value: float
    zscore: float
    mean: float
    sigma: float
    window_start: datetime
    window_end: datetime
    kpi: dict[str, Any]

    def to_incident(self) -> dict[str, Any]:
        return {
            "service": self.service,
            "metric": self.metric,
            "value": self.value,
            "zscore": round(self.zscore, 3),
            "baseline_mean": self.mean,
            "baseline_sigma": self.sigma,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "kpi": self.kpi,
            "status": "open",
        }


def _ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.fromisoformat(str(value))


def fill_gaps(series: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the series with one entry per 30 s window, oldest first.

    A missing window means no traffic (data contract), so it becomes 0 calls, 0 request
    rate and 0 error rate; latency is unknown (None).
    """
    if not series:
        return []
    by_start = {_ts(k["window_start"]): k for k in series}
    starts = sorted(by_start)
    out: list[dict[str, Any]] = []
    t = starts[0]
    step = timedelta(seconds=WINDOW_S)
    while t <= starts[-1]:
        doc = by_start.get(t)
        if doc is None:
            doc = {
                "service": series[0].get("service"),
                "window_start": t,
                "window_end": t + step,
                "calls": 0,
                "errors": 0,
                "request_rate": 0.0,
                "error_rate": 0.0,
                "p95_ms": None,
            }
        out.append(doc)
        t += step
    return out


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def evaluate(
    service: str,
    series: list[dict[str, Any]],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    min_samples: int = MIN_SAMPLES,
    rules: dict[str, MetricRule] = RULES,
) -> list[Anomaly]:
    """Score the newest window of `series` (oldest first) against the windows before it."""
    windows = fill_gaps(series)
    if len(windows) < 2:
        return []
    current, history = windows[-1], windows[:-1][-HISTORY_WINDOWS:]
    calls = _num(current.get("calls")) or 0.0
    anomalies: list[Anomaly] = []
    for metric, rule in rules.items():
        value = _num(current.get(metric))
        if value is None or calls < rule.min_calls:
            continue
        past = [v for v in (_num(w.get(metric)) for w in history) if v is not None]
        if len(past) < min_samples:
            continue
        mean, sigma = baseline(past, min_sigma=rule.min_sigma)
        z = (value - mean) / sigma
        if rule.direction == "up":
            hit = z >= threshold and value >= rule.min_value
        else:
            hit = abs(z) >= threshold
        if hit:
            anomalies.append(
                Anomaly(
                    service=service,
                    metric=metric,
                    value=value,
                    zscore=z,
                    mean=mean,
                    sigma=sigma,
                    window_start=_ts(current["window_start"]),
                    window_end=_ts(current.get("window_end") or current["window_start"]),
                    kpi={k: v for k, v in current.items() if k != "_id"},
                )
            )
    return anomalies


class Detector:
    def __init__(self) -> None:
        self.last_scored: dict[str, datetime] = {}

    def run_once(self, now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        raised = 0
        for service in redis_store.list_services():
            series = redis_store.get_kpi_series(service, HISTORY_WINDOWS + 1)
            if not series:
                continue
            newest = _ts(series[-1]["window_start"])
            if self.last_scored.get(service) == newest:
                continue  # already scored this window
            newest_end = _ts(series[-1].get("window_end") or newest)
            if (now - newest_end).total_seconds() > MAX_WINDOW_AGE_S:
                continue  # service idle or consumer behind: nothing fresh to score
            self.last_scored[service] = newest
            for anomaly in evaluate(service, series):
                key = f"{service}:{anomaly.metric}"
                if not redis_store.try_acquire_incident_lock(key, DEDUP_TTL_S):
                    log.debug("duplicate anomaly %s suppressed", key)
                    continue
                incident_id = mongodb.insert_incident(anomaly.to_incident())
                log.warning(
                    "incident %s: %s %s=%.4g (mean %.4g, z=%.2f)",
                    incident_id, service, anomaly.metric, anomaly.value, anomaly.mean,
                    anomaly.zscore,
                )
                raised += 1
        return raised


def main() -> None:
    log.info(
        "detector started (interval %ss, warm-up %s windows, threshold %s)",
        POLL_INTERVAL_S, MIN_SAMPLES, DEFAULT_THRESHOLD,
    )
    detector = Detector()
    while True:
        try:
            detector.run_once()
        except Exception:
            log.exception("detection cycle failed")
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
