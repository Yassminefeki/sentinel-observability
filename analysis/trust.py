"""Observability trust score: how much the evidence behind an incident can be trusted.

0-100 per incident, four components of 25 points each:

- freshness: delay between the end of the anomalous window and the detection (a slow or
  stalled pipeline means stale data);
- observations: KPI windows available in the last 15 minutes and calls in the anomalous
  window (a z-score over 3 calls is weak evidence);
- signals: metrics, traces and logs each present (a source that answered with nothing counts
  half, a source that failed counts zero);
- graph: the service is known in Neo4j with neighbours, dependencies or upstream callers.

The score is stored on the incident, shown on the dashboard and given to the LLM. With
AUTO_ROLLBACK on, a flag rollback runs without an operator only when both the trust score and
the detection confidence are high (see `allows_auto_rollback`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

HIGH = 75
MEDIUM = 50
# Freshness: full score up to FRESH_S of delay, zero from STALE_S.
FRESH_S = 60.0
STALE_S = 600.0
# Observations: full score with this many windows (15 min of 30 s windows) and calls.
FULL_WINDOWS = 30
FULL_CALLS = 30
# Detection confidence for z-score anomalies (the detector's threshold is 3).
Z_HIGH = 6.0
Z_MEDIUM = 4.0
# Automatic rollback also needs enough traffic behind the anomaly: in the demo, payment runs
# at 1-2 calls per window, where a z-score of 6 is a handful of failed calls (review of #19).
AUTO_ROLLBACK_MIN_CALLS = 10


def _dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def _num(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, list):  # low-volume rules store one value per window
        return sum(_num(v) for v in value)
    return 0.0


def _answered(section: Any) -> bool:
    return not (isinstance(section, dict) and "error" in section)


def _items(section: Any) -> int:
    if isinstance(section, list):
        return len(section)
    if isinstance(section, dict) and "error" not in section:
        return len(section)
    return 0


def _signal(sections: list[Any]) -> float:
    """1 if a source returned data, 0.5 if every answer was empty, 0 if all failed."""
    if any(_items(s) for s in sections):
        return 1.0
    return 0.5 if any(_answered(s) for s in sections) else 0.0


def level(score: int) -> str:
    return "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"


def trust_score(incident: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any]:
    """Score the evidence of one incident. Pure: everything comes from its arguments."""
    notes: list[str] = []

    end, created = _dt(incident.get("window_end")), _dt(incident.get("created_at"))
    if end and created:
        delay = max(0.0, (created - end).total_seconds())
        freshness = min(1.0, max(0.0, (STALE_S - delay) / (STALE_S - FRESH_S)))
        if freshness < 1:
            notes.append(f"detected {delay:.0f} s after the window ended")
    else:
        freshness = 0.5
        notes.append("detection delay unknown")

    history = evidence.get("kpi_history")
    windows = _items(history) if isinstance(history, list) else 0
    calls = _num((incident.get("kpi") or {}).get("calls"))
    observations = 0.5 * min(1.0, windows / FULL_WINDOWS) + 0.5 * min(1.0, calls / FULL_CALLS)
    if windows < FULL_WINDOWS:
        notes.append(f"{windows}/{FULL_WINDOWS} KPI windows in the last 15 min")
    if calls < FULL_CALLS:
        notes.append(f"{calls:.0f} calls in the anomalous window")

    metrics = _signal([history])
    traces = _signal([evidence.get("error_spans"), evidence.get("slowest_spans")])
    logs = _signal([evidence.get("top_error_logs"), evidence.get("recent_logs")])
    for name, value in (("metrics", metrics), ("traces", traces), ("logs", logs)):
        if value == 0:
            notes.append(f"{name} source unavailable")
        elif value < 1:
            notes.append(f"no {name} in the window")
    signals = (metrics + traces + logs) / 3

    neighbours = evidence.get("neighbours")
    others = [evidence.get("dependencies"), evidence.get("upstream_impact")]
    if not _answered(neighbours):
        graph = 0.0
        notes.append("service graph unavailable")
    else:
        graph = (0.7 if _items(neighbours) else 0.0) + (0.3 if any(map(_items, others)) else 0.0)
        if graph < 1:
            notes.append("service poorly covered by the graph")

    components = {
        "freshness": round(25 * freshness),
        "observations": round(25 * observations),
        "signals": round(25 * signals),
        "graph": round(25 * graph),
    }
    score = sum(components.values())
    return {"score": score, "level": level(score), "components": components, "notes": notes}


def detection_confidence(incident: dict[str, Any]) -> str:
    """How strong the detection itself is: high, medium or low."""
    method = incident.get("detection_method") or "zscore"
    if method == "zscore":
        z = abs(_num(incident.get("zscore")))
        return "high" if z >= Z_HIGH else "medium" if z >= Z_MEDIUM else "low"
    if method == "low_volume":
        # Already confirmed over several windows; near-total failure is unambiguous.
        return "high" if _num(incident.get("value")) >= 0.8 else "medium"
    return "medium"


def observed_calls(incident: dict[str, Any]) -> float:
    """Calls behind the anomaly: the window's calls, or the sum over the windows a
    low-volume rule confirmed on."""
    return _num((incident.get("kpi") or {}).get("calls"))


def allows_auto_rollback(incident: dict[str, Any], trust: dict[str, Any] | None) -> bool:
    """High trust, high detection confidence and at least AUTO_ROLLBACK_MIN_CALLS calls."""
    return (
        bool(trust)
        and trust.get("level") == "high"
        and detection_confidence(incident) == "high"
        and observed_calls(incident) >= AUTO_ROLLBACK_MIN_CALLS
    )


def summary(trust: dict[str, Any] | None) -> str:
    """One line for the prompt and the dashboard."""
    if not trust:
        return "not computed"
    notes = "; ".join(trust.get("notes") or []) or "complete evidence"
    return f"{trust.get('score')}/100 ({trust.get('level')}): {notes}"
