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


# ------------------------------------------------------------ plain words for the demo
SENTENCE = (
    "Sentinel watches a live online shop (the OpenTelemetry Demo), notices when a service "
    "starts failing or slowing down, explains why with an AI report built from four NoSQL "
    "databases, and proposes a fix that an operator approves."
)

GLOSSARY = {
    "z-score": "How unusual a value is: how many standard deviations it sits from the "
    "service's normal level over the last hour. Sentinel raises an incident above 3.",
    "p95": "95th-percentile latency: 95 % of requests were faster than this, in milliseconds.",
    "trust score": "0 to 100: how fresh and complete the evidence behind the incident is "
    "(freshness, number of observations, logs and traces, dependency graph). High is 75 or more.",
    "blast radius": "The services that would suffer if this one failed: every service that "
    "calls it, directly or through others.",
    "error rate": "Share of requests that failed during a 30-second window.",
    "request rate": "Requests per second during a 30-second window.",
    "baseline": "The service's normal level: the average of its last hour of 30-second "
    "windows, leaving out known incidents.",
    "detection confidence": "How clear-cut the detection itself is: high for a z-score of 6 "
    "or more (or 80 % errors on a quiet service), medium from 4.",
    "window": "Sentinel cuts the telemetry into 30-second windows and scores each one.",
}

# One meaning per colour everywhere, always with a word next to it.
HEALTH = {
    "ok": ("🟢", "OK", "#2e7d32"),
    "late": ("🟠", "Late", "#ef6c00"),
    "down": ("🔴", "Down", "#c62828"),
    "healthy": ("🟢", "Healthy", "#2e7d32"),
    "degraded": ("🟠", "Degraded", "#ef6c00"),
    "idle": ("⚪", "No traffic", "#757575"),
    "unknown": ("⚪", "Unknown", "#757575"),
}


_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
_URI_CREDS = re.compile(r"(\w+://)[^/@\s]+@")


def redact(text: str) -> str:
    """Hide IP addresses and credentials in URIs before showing a message on screen."""
    return _URI_CREDS.sub(r"\1***@", _IP.sub("<address>", text))


def health_word(state: str) -> str:
    icon, word, _ = HEALTH.get(state, HEALTH["unknown"])
    return f"{icon} {word}"


def health_colour(state: str) -> str:
    return HEALTH.get(state, HEALTH["unknown"])[2]


def stage_state(age_s: float | None, late_s: float = 90, down_s: float = 300) -> str:
    """'ok' / 'late' / 'down' from the age of a stage's last sign of life."""
    if age_s is None:
        return "down"
    if age_s <= late_s:
        return "ok"
    return "late" if age_s <= down_s else "down"


def age_words(age_s: float | None) -> str:
    if age_s is None:
        return "never"
    age_s = max(0.0, age_s)
    if age_s < 90:
        return f"{age_s:.0f} s ago"
    if age_s < 90 * 60:
        return f"{age_s / 60:.0f} min ago"
    return f"{age_s / 3600:.1f} h ago"


def count_words(n: Any, unit: str) -> str:
    if not isinstance(n, int | float):
        return f"- {unit}"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} M {unit}"
    if n >= 10_000:
        return f"{n / 1000:.0f} k {unit}"
    return f"{n:,.0f} {unit}".replace(",", " ")


# Not shop services: the traffic generator and the browser spans (as in the detector).
NOT_SERVICES = frozenset({"load-generator", "frontend-web"})
ERROR_DEGRADED = 0.05  # 5 % errors in the last window
RECENT_INCIDENT_S = 15 * 60


def service_health(
    kpi: dict[str, Any] | None,
    incidents: list[dict[str, Any]],
    now: datetime | None = None,
    stale_s: float = 180,
) -> str:
    """'healthy' / 'degraded' / 'down' / 'idle' for one service.

    down: no closed window for `stale_s` while it used to send telemetry; degraded: an
    unresolved incident from the last 15 minutes, or 5 % errors or more in the last window.
    """
    now = now or datetime.now(UTC)
    if not kpi:
        return "idle"
    end = _as_dt(kpi.get("window_end")) or _as_dt(kpi.get("window_start"))
    if end is None or (now - end).total_seconds() > stale_s:
        return "down"
    service = kpi.get("service")
    for inc in incidents:
        created = _as_dt(inc.get("created_at"))
        if (
            inc.get("service") == service
            and inc.get("status") != "resolved"
            and created is not None
            and (now - created).total_seconds() <= RECENT_INCIDENT_S
        ):
            return "degraded"
    err = kpi.get("error_rate")
    if isinstance(err, int | float) and err >= ERROR_DEGRADED:
        return "degraded"
    return "healthy"


def seen_within(kpi: dict[str, Any] | None, now: datetime, seconds: float) -> bool:
    """True if the service's latest window ended less than `seconds` ago."""
    if not kpi:
        return False
    end = _as_dt(kpi.get("window_end")) or _as_dt(kpi.get("window_start"))
    return end is not None and (now - end).total_seconds() <= seconds


def recent_active(rows: list[dict[str, Any]], now: datetime | None = None) -> list[dict]:
    """Unresolved incidents of the last 15 minutes: what the demo calls 'active'."""
    now = now or datetime.now(UTC)
    out = []
    for inc in rows:
        created = _as_dt(inc.get("created_at"))
        if (
            inc.get("status") != "resolved"
            and created is not None
            and (now - created).total_seconds() <= RECENT_INCIDENT_S
        ):
            out.append(inc)
    return out


STATUS_WORDS = {
    "open": "detected, waiting for the analysis",
    "analyzing": "being analysed",
    "action_proposed": "analysed, a fix is proposed",
    "resolved": "resolved",
}


def plain_metric(metric: str | None) -> str:
    return METRIC_LABEL.get(metric or "", (metric or "?").replace("_", " "))


def incident_summary(inc: dict[str, Any], now: datetime | None = None) -> str:
    """One plain sentence: what broke, which service, since when, status."""
    metric = inc.get("metric")
    value = format_value(metric, inc.get("value"))
    normal = format_value(metric, inc.get("baseline_mean"))
    verb = "dropped to" if _below(inc) else "rose to"
    # window_end: for the low-volume rules window_start is the start of the look-back.
    since = clock(inc.get("window_end") or inc.get("created_at"))
    status = STATUS_WORDS.get(inc.get("status") or "open", inc.get("status") or "?")
    return (
        f"The **{plain_metric(metric)}** of **{inc.get('service', '?')}** {verb} **{value}** "
        f"(normally {normal}) in the window ending {since}, detected "
        f"{ago(inc.get('created_at'), now)}. "
        f"Status: **{status}**."
    )


def _below(inc: dict[str, Any]) -> bool:
    v, m = inc.get("value"), inc.get("baseline_mean")
    return isinstance(v, int | float) and isinstance(m, int | float) and v < m


def trust_sentence(inc: dict[str, Any]) -> str | None:
    """The trust score in one line a newcomer can read."""
    trust = inc.get("trust")
    if not isinstance(trust, dict) or "score" not in trust:
        return None
    level = trust.get("level", "?")
    meaning = {
        "high": "the evidence is fresh and complete, the report can be relied on",
        "medium": "some evidence is missing, read the report with care",
        "low": "little evidence, treat the report as a hint only",
    }.get(level, "")
    notes = trust.get("notes") or []
    why = f" ({'; '.join(notes)})" if notes else ""
    return (
        f"{TRUST_ICON.get(level, '⚪')} Trust score **{trust['score']}/100** ({level}): "
        f"{meaning}{why}."
    )
