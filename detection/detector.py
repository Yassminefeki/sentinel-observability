"""Z-score detector on the per-service KPI windows written by the metrics consumer.

Input: `sentinel:kpi:series:<service>` in Redis (last 2 h of 30 s windows, see
docs/data-model.md). Each new window of each service is scored once against the windows
before it; anomalies become incidents in MongoDB, deduplicated with Redis SET NX EX.
"""

from __future__ import annotations

import os
import statistics
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from common.config import setup_logging
from common.connectivity import startup_check
from detection.baseline import (
    Interval,
    clean_history,
    experiment_intervals,
    incident_intervals,
)
from detection.statistical_methods import DEFAULT_THRESHOLD, baseline
from storage import mongodb, redis_store

log = setup_logging("detector")

POLL_INTERVAL_S = 15
DEDUP_TTL_S = 300
WINDOW_S = 30
HISTORY_WINDOWS = 120  # 1 h of baseline
MIN_SAMPLES = 20  # 10 min warm-up per service
MAX_WINDOW_AGE_S = 120  # ignore a service whose newest window is older than this
# A gap longer than this is a pipeline outage (PCs off, consumers down), not quiet traffic:
# the windows before it are dropped and the baseline starts again after a new warm-up.
MAX_FILL_GAP_WINDOWS = 30  # 15 min

# Not backend services: the traffic generator (its errors are mostly calls to services that
# minimal mode does not start) and browser spans (flushed in bursts).
EXCLUDED_SERVICES = frozenset({"load-generator", "frontend-web"})


@dataclass(frozen=True)
class LowVolumeRule:
    """Error rule for services with too few calls per window for a z-score.

    Over the last `windows` windows (the newest one included, and it must contain an
    error): at least `min_errors` errors, an error ratio of at least `min_ratio`, and at
    least `min_increase` above the service's historical error ratio.
    """

    windows: int = 5
    min_errors: float = 3
    min_ratio: float = 0.5
    min_increase: float = 0.3
    min_history_calls: float = 10


LOW_VOLUME = LowVolumeRule()


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass(frozen=True)
class LowVolumeLatencyRule:
    """Latency rule for services with too few calls per window for the p95 z-score.

    Fires when the newest window has 1 to `max_calls - 1` calls and, among the last
    `lookback` windows, at least `confirm` windows with traffic (the newest included) have
    a p95 at least `factor` times the baseline median AND `min_delta_ms` above it.
    The baseline is the median p95 of earlier windows with traffic (at least
    `min_baseline_windows` of them). Thresholds can be set in .env (DETECTOR_LATENCY_*).
    """

    factor: float = 3.0
    min_delta_ms: float = 200.0
    confirm: int = 2
    lookback: int = 4
    min_baseline_windows: int = 10
    max_calls: float = 5

    @classmethod
    def from_env(cls) -> LowVolumeLatencyRule:
        return cls(
            factor=_env_float("DETECTOR_LATENCY_FACTOR", 3.0),
            min_delta_ms=_env_float("DETECTOR_LATENCY_MIN_DELTA_MS", 200.0),
            confirm=int(_env_float("DETECTOR_LATENCY_CONFIRM", 2)),
            lookback=int(_env_float("DETECTOR_LATENCY_LOOKBACK", 4)),
        )


LOW_VOLUME_LATENCY = LowVolumeLatencyRule.from_env()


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
    method: str = "zscore"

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
            "detection_method": self.method,
            "status": "open",
        }


def _ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.fromisoformat(str(value))


def fill_gaps(
    series: list[dict[str, Any]], max_gap_windows: int = MAX_FILL_GAP_WINDOWS
) -> list[dict[str, Any]]:
    """Return the series with one entry per 30 s window, oldest first.

    A missing window means no traffic (data contract), so it becomes 0 calls, 0 request
    rate and 0 error rate; latency is unknown (None). A run of more than `max_gap_windows`
    missing windows means no data at all (e.g. overnight, Redis still holding yesterday's
    windows): everything before it is dropped, instead of turning hours of missing data into
    a zero-traffic baseline that flags every service's normal request rate.
    """
    if not series:
        return []
    by_start = {_ts(k["window_start"]): k for k in series}
    starts = sorted(by_start)
    for i in range(len(starts) - 1, 0, -1):
        if (starts[i] - starts[i - 1]).total_seconds() / WINDOW_S - 1 > max_gap_windows:
            starts = starts[i:]
            break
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
    low_volume: LowVolumeRule | None = LOW_VOLUME,
    low_volume_latency: LowVolumeLatencyRule | None = LOW_VOLUME_LATENCY,
    excluded: list[Interval] | None = None,
) -> list[Anomaly]:
    """Score the newest window of `series` (oldest first) against the windows before it.

    `excluded` intervals (experiments, recent incidents) are removed from the baselines
    only; the windows being scored are always kept.
    """
    windows = fill_gaps(series)
    if len(windows) < 2:
        return []
    excluded = excluded or []
    current = windows[-1]
    history = clean_history(windows[:-1][-HISTORY_WINDOWS:], excluded)
    calls = _num(current.get("calls")) or 0.0
    anomalies: list[Anomaly] = []
    error_rule = rules.get("error_rate")
    if low_volume and error_rule and calls < error_rule.min_calls:
        hit = _low_volume_errors(service, windows, low_volume, error_rule, min_samples, excluded)
        if hit:
            anomalies.append(hit)
    latency_rule = rules.get("p95_ms")
    if low_volume_latency and latency_rule and 1 <= calls < latency_rule.min_calls:
        hit = _low_volume_latency(service, windows, low_volume_latency, excluded)
        if hit:
            anomalies.append(hit)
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


def _low_volume_errors(
    service: str,
    windows: list[dict[str, Any]],
    rule: LowVolumeRule,
    error_rule: MetricRule,
    min_samples: int,
    excluded: list[Interval] | None = None,
) -> Anomaly | None:
    current = windows[-1]
    if (_num(current.get("errors")) or 0) <= 0:
        return None  # only fire while errors are still happening
    recent = windows[-rule.windows :]
    history = clean_history(windows[: -rule.windows][-HISTORY_WINDOWS:], excluded or [])
    if len(history) < min_samples:
        return None
    errors = sum(_num(w.get("errors")) or 0 for w in recent)
    calls = sum(_num(w.get("calls")) or 0 for w in recent)
    hist_errors = sum(_num(w.get("errors")) or 0 for w in history)
    hist_calls = sum(_num(w.get("calls")) or 0 for w in history)
    if calls <= 0 or hist_calls < rule.min_history_calls:
        return None
    ratio, hist_ratio = errors / calls, hist_errors / hist_calls
    if errors < rule.min_errors or ratio < rule.min_ratio or ratio - hist_ratio < rule.min_increase:
        return None
    past = [_num(w.get("error_rate")) or 0.0 for w in history if (_num(w.get("calls")) or 0) > 0]
    sigma = baseline(past, min_sigma=error_rule.min_sigma)[1] if len(past) >= 2 else 1.0
    return Anomaly(
        service=service,
        metric="error_rate",
        value=ratio,
        zscore=(ratio - hist_ratio) / sigma,
        mean=hist_ratio,
        sigma=sigma,
        window_start=_ts(recent[0]["window_start"]),
        window_end=_ts(current.get("window_end") or current["window_start"]),
        kpi={"errors": errors, "calls": calls, "windows": len(recent)},
        method="low_volume",
    )


def _low_volume_latency(
    service: str,
    windows: list[dict[str, Any]],
    rule: LowVolumeLatencyRule,
    excluded: list[Interval] | None = None,
) -> Anomaly | None:
    current = windows[-1]
    recent = windows[-rule.lookback :]
    history = clean_history(windows[: -rule.lookback][-HISTORY_WINDOWS:], excluded or [])
    past = [
        v
        for w in history
        if (_num(w.get("calls")) or 0) > 0 and (v := _num(w.get("p95_ms"))) is not None
    ]
    if len(past) < rule.min_baseline_windows:
        return None
    median = statistics.median(past)

    def slow(w: dict[str, Any]) -> bool:
        p95 = _num(w.get("p95_ms"))
        return (
            (_num(w.get("calls")) or 0) > 0
            and p95 is not None
            and p95 >= rule.factor * median
            and p95 - median >= rule.min_delta_ms
        )

    if not slow(current):
        return None
    confirmed = [w for w in recent if slow(w)]
    if len(confirmed) < rule.confirm:
        return None
    value = _num(current.get("p95_ms")) or 0.0
    sigma = max(statistics.pstdev(past), 5.0)
    return Anomaly(
        service=service,
        metric="p95_ms",
        value=value,
        zscore=(value - median) / sigma,
        mean=median,
        sigma=sigma,
        window_start=_ts(confirmed[0]["window_start"]),
        window_end=_ts(current.get("window_end") or current["window_start"]),
        kpi={
            "p95_ms": [_num(w.get("p95_ms")) for w in recent],
            "calls": [_num(w.get("calls")) for w in recent],
            "baseline_median_ms": median,
            "confirmed_windows": len(confirmed),
        },
        method="low_volume_latency",
    )


EXCLUSION_REFRESH_S = 60
EXCLUSION_LOOKBACK = timedelta(hours=3)


class Detector:
    def __init__(self) -> None:
        self.last_scored: dict[str, datetime] = {}
        self._exclusions_at: datetime | None = None
        self._experiments: list[Interval] = []
        self._incidents: list[dict[str, Any]] = []

    def _refresh_exclusions(self, now: datetime) -> None:
        """Re-read experiments and recent incidents at most once a minute (two small
        MongoDB queries); on failure keep the previous ones."""
        if (
            self._exclusions_at
            and (now - self._exclusions_at).total_seconds() < EXCLUSION_REFRESH_S
        ):
            return
        try:
            since = now - EXCLUSION_LOOKBACK
            self._experiments = experiment_intervals(mongodb.list_experiments(since, now))
            self._incidents = mongodb.incidents_between(since, now)
            self._exclusions_at = now
        except Exception as exc:
            log.warning("cannot read experiments/incidents for baseline exclusions: %s", exc)

    def exclusions(self, service: str) -> list[Interval]:
        return self._experiments + incident_intervals(service, self._incidents)

    def run_once(self, now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        raised = 0
        self._refresh_exclusions(now)
        for service in redis_store.list_services():
            if service in EXCLUDED_SERVICES:
                continue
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
            for anomaly in evaluate(service, series, excluded=self.exclusions(service)):
                key = f"{service}:{anomaly.metric}"
                if not redis_store.try_acquire_incident_lock(key, DEDUP_TTL_S):
                    log.debug("duplicate anomaly %s suppressed", key)
                    continue
                incident_id = mongodb.insert_incident(anomaly.to_incident())
                log.warning(
                    "incident %s: %s %s=%.4g (mean %.4g, z=%.2f, %s)",
                    incident_id,
                    service,
                    anomaly.metric,
                    anomaly.value,
                    anomaly.mean,
                    anomaly.zscore,
                    anomaly.method,
                )
                raised += 1
        return raised


def main() -> None:
    log.info(
        "detector started (interval %ss, warm-up %s windows, threshold %s)",
        POLL_INTERVAL_S,
        MIN_SAMPLES,
        DEFAULT_THRESHOLD,
    )
    startup_check("detector", ["mongodb", "redis"], log)
    detector = Detector()
    while True:
        try:
            detector.run_once()
        except Exception:
            log.exception("detection cycle failed")
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
