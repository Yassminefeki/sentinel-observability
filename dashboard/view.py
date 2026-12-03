"""Pure formatting helpers for the dashboard (no Streamlit, so they are unit tested)."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

STATUS_ICON = {
    "open": "🔴",
    "analyzing": "🟠",
    "action_proposed": "🟡",
    "resolved": "🟢",
}
ACTION_ICON = {
    "proposed": "⏳",
    "approved": "👍",
    "executing": "⚙️",
    "done": "✅",
    "manual": "📝",
    "failed": "❌",
    "rejected": "🚫",
}
METHOD_LABEL = {
    "zscore": "z-score",
    "low_volume": "low-volume error rule",
    "low_volume_latency": "low-volume latency rule",
}
METRIC_LABEL = {
    "error_rate": "error rate",
    "p95_ms": "p95 latency",
    "p99_ms": "p99 latency",
    "request_rate": "request rate",
}
# Unresolved incidents first (most urgent state first), newest first inside a state.
STATUS_ORDER = {"open": 0, "analyzing": 1, "action_proposed": 2, "resolved": 3}


def _as_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def ago(value: Any, now: datetime | None = None) -> str:
    """'45 s ago', '3 min ago', '2 h ago', or '-' if the value is not a time."""
    dt = _as_dt(value)
    if dt is None:
        return "-"
    seconds = max(0, int(((now or datetime.now(UTC)) - dt).total_seconds()))
    if seconds < 90:
        return f"{seconds} s ago"
    if seconds < 90 * 60:
        return f"{seconds // 60} min ago"
    if seconds < 48 * 3600:
        return f"{seconds // 3600} h ago"
    return f"{seconds // 86400} d ago"


def clock(value: Any) -> str:
    dt = _as_dt(value)
    return dt.astimezone(UTC).strftime("%H:%M:%S UTC") if dt else "-"


def format_value(metric: str | None, value: Any) -> str:
    if not isinstance(value, int | float):
        return "-"
    if metric == "error_rate":
        return f"{value:.0%}"
    if metric and metric.endswith("_ms"):
        return f"{value:.0f} ms"
    if metric == "request_rate":
        return f"{value:.2f}/s"
    return f"{value:.4g}"


def detection_label(inc: dict[str, Any]) -> str:
    method = inc.get("detection_method") or "zscore"
    label = METHOD_LABEL.get(method, method)
    z = inc.get("zscore")
    if method == "zscore" and isinstance(z, int | float):
        return f"{label}, z = {z:.1f}"
    return label


def incident_title(inc: dict[str, Any], now: datetime | None = None, with_age: bool = True) -> str:
    """One line per incident; never fails on missing fields (old or partial documents).

    with_age=False keeps the text stable between refreshes (an expander whose label changes is
    redrawn closed, so live refresh would collapse the incident being read).
    """
    status = inc.get("status") or "open"
    metric = inc.get("metric")
    created = clock(inc.get("created_at"))
    if with_age:
        created += f", {ago(inc.get('created_at'), now)}"
    return (
        f"{STATUS_ICON.get(status, '⚪')} **{inc.get('service', '?')}**: "
        f"{METRIC_LABEL.get(metric, metric or '?')} {format_value(metric, inc.get('value'))} "
        f"({detection_label(inc)}) · {status.replace('_', ' ')} · {created}"
    )


def sort_incidents(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def key(inc: dict[str, Any]) -> tuple[int, float]:
        created = _as_dt(inc.get("created_at"))
        return STATUS_ORDER.get(inc.get("status"), 4), -(created.timestamp() if created else 0)

    return sorted(rows, key=key)


def pending_operator_actions(rows: list[dict[str, Any]]) -> int:
    return sum(
        1
        for inc in rows
        if inc.get("status") != "resolved"
        for a in inc.get("actions") or []
        if a.get("mode") == "operator" and a.get("status", "proposed") == "proposed"
    )


def consumer_state(stats: dict[str, Any] | None, now_s: float, stale_s: float = 120) -> str:
    """'up', 'stale' (heartbeat older than stale_s) or 'down' (no heartbeat)."""
    if not stats:
        return "down"
    try:
        age = now_s - float(stats.get("time", 0))
    except (TypeError, ValueError):
        return "stale"
    return "up" if age <= stale_s else "stale"


def audit_line(event: dict[str, Any]) -> str:
    """Human-readable audit entry: time, actor and what changed."""
    details = event.get("details") or {}
    what = event.get("action", "?")
    if what == "action.transition":
        what = (
            f"action `{details.get('action_id', '?')}` "
            f"{details.get('from', '?')} → {details.get('to', '?')}"
        )
    elif what == "incident.update":
        fields = details.get("fields") or []
        names = ", ".join(sorted(fields)) if isinstance(fields, dict | list) else str(fields)
        what = f"incident updated ({names or 'no field'})"
        if details.get("status"):
            what += f", status → {details['status']}"
    return f"`{clock(event.get('time'))}` **{event.get('actor', '?')}**: {what}"


def incident_markers(rows: list[dict[str, Any]], service: str) -> list[dict[str, Any]]:
    """Incident times for one service, to draw as vertical rules on its KPI charts."""
    out = []
    for inc in rows:
        if inc.get("service") != service:
            continue
        when = _as_dt(inc.get("window_end")) or _as_dt(inc.get("created_at"))
        if when is None:
            continue
        metric = inc.get("metric")
        out.append(
            {
                "time": when,
                "metric": metric,
                "label": f"{METRIC_LABEL.get(metric, metric or '?')} "
                f"({METHOD_LABEL.get(inc.get('detection_method') or 'zscore', '?')})",
            }
        )
    return out


_HEADING = re.compile(r"^(#{1,6})(?=\s)", re.MULTILINE)


def demote_headings(markdown: str | None, level: int = 4) -> str:
    """Render the LLM report's headings at `level` at most, so they fit inside an incident."""
    return _HEADING.sub(lambda m: "#" * max(level, len(m.group(1))), markdown or "")


TRUST_ICON = {"high": "🟢", "medium": "🟡", "low": "🔴"}


def trust_line(inc: dict[str, Any]) -> str | None:
    """'🟢 Trust 82/100 (high) · confidence high: <notes>', or None for older incidents."""
    trust = inc.get("trust")
    if not isinstance(trust, dict) or "score" not in trust:
        return None
    lvl = trust.get("level", "?")
    parts = [f"{TRUST_ICON.get(lvl, '⚪')} Observability trust **{trust['score']}/100** ({lvl})"]
    if inc.get("detection_confidence"):
        parts.append(f"detection confidence **{inc['detection_confidence']}**")
    comps = trust.get("components") or {}
    if comps:
        parts.append(", ".join(f"{k} {v}/25" for k, v in comps.items()))
    line = " · ".join(parts)
    notes = trust.get("notes") or []
    return line + (f"  \n_{'; '.join(notes)}_" if notes else "")
