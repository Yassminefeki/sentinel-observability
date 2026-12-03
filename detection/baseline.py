"""Which KPI windows may be used as a baseline (pure functions, no I/O).

A window that overlaps an injected fault or a recent incident is not "normal" and would
inflate the baseline, hiding the next anomaly. Only baseline windows are removed: the
windows being scored are never excluded, otherwise an ongoing fault would hide itself.

- Experiments (MongoDB `experiments`, written by experiments/scenarios.py): every run with
  a fault flag excludes [start, end + EXPERIMENT_GRACE] for every service, because a fault
  spreads to callers. Baseline runs (no flag) exclude nothing.
- Incidents: an incident excludes [window_start - INCIDENT_BEFORE, created_at +
  INCIDENT_AFTER] for its own service. A fixed span is used instead of "until resolved",
  because most incidents are never marked resolved and would block the baseline forever.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

Interval = tuple[datetime, datetime]


def _seconds(name: str, default: int) -> timedelta:
    return timedelta(seconds=int(os.environ.get(name, default)))


EXPERIMENT_GRACE = _seconds("DETECTOR_EXPERIMENT_GRACE_S", 120)
INCIDENT_BEFORE = _seconds("DETECTOR_INCIDENT_BEFORE_S", 120)
INCIDENT_AFTER = _seconds("DETECTOR_INCIDENT_AFTER_S", 900)


def _ts(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    dt = datetime.fromisoformat(str(value))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def experiment_intervals(experiments: Iterable[dict[str, Any]],
                         grace: timedelta = EXPERIMENT_GRACE) -> list[Interval]:
    out = []
    for e in experiments:
        start = _ts(e.get("start"))
        if not e.get("flag") or start is None:
            continue  # baseline run: no fault injected
        end = _ts(e.get("end")) or start + timedelta(seconds=e.get("duration_s") or 300)
        out.append((start, end + grace))
    return out


def incident_intervals(service: str, incidents: Iterable[dict[str, Any]],
                       before: timedelta = INCIDENT_BEFORE,
                       after: timedelta = INCIDENT_AFTER) -> list[Interval]:
    out = []
    for inc in incidents:
        if inc.get("service") != service:
            continue
        created = _ts(inc.get("created_at"))
        if created is None:
            continue
        start = _ts(inc.get("window_start")) or created
        out.append((start - before, created + after))
    return out


def overlaps(window: dict[str, Any], intervals: Iterable[Interval]) -> bool:
    start = _ts(window.get("window_start"))
    if start is None:
        return False
    end = _ts(window.get("window_end")) or start + timedelta(seconds=30)
    return any(start < b and end > a for a, b in intervals)


def clean_history(windows: list[dict[str, Any]],
                  intervals: list[Interval]) -> list[dict[str, Any]]:
    """Baseline windows that overlap none of the intervals."""
    if not intervals:
        return windows
    return [w for w in windows if not overlaps(w, intervals)]
