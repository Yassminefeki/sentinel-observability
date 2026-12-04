"""An incident told as a story: timeline, evidence by database, report sections.

Pure functions over the incident, its audit trail, the experiments and the evidence dict
built by analysis.evidence_builder, so they are unit tested without a database.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from dashboard.view import _as_dt, format_value, plain_metric

# ------------------------------------------------------------------ timeline
ACTION_WORDS = {
    "disable_feature_flags": "switch the faulty feature flag off (rollback)",
    "restart_service": "restart the service",
    "notify": "notify the team",
    "annotate": "attach the report to the incident",
    "scale_service": "add capacity",
}
EXPERIMENT_GRACE = timedelta(minutes=10)


def action_words(kind: str | None) -> str:
    return ACTION_WORDS.get(kind or "", (kind or "?").replace("_", " "))


def matching_experiment(inc: dict[str, Any], experiments: list[dict[str, Any]]) -> dict | None:
    """The fault injection that explains this incident, if one was running for its service."""
    when = _as_dt(inc.get("window_end")) or _as_dt(inc.get("created_at"))
    if when is None:
        return None
    service = inc.get("service")
    best = None
    for exp in experiments:
        start, end = _as_dt(exp.get("start")), _as_dt(exp.get("end"))
        if start is None or not exp.get("flag"):
            continue
        services = {exp.get("target_service"), *(exp.get("also_affected") or [])}
        if service not in services:
            continue
        if start <= when <= (end or when) + EXPERIMENT_GRACE and (
            best is None or start > _as_dt(best["start"])
        ):
            best = exp
    return best


def _step(key: str, label: str, when: Any, detail: str = "", done: bool = True) -> dict:
    return {"key": key, "label": label, "time": _as_dt(when), "detail": detail, "done": done}


def timeline(
    inc: dict[str, Any],
    audit: list[dict[str, Any]],
    experiment: dict[str, Any] | None = None,
    recovered_at: datetime | None = None,
) -> list[dict[str, Any]]:
    """Ordered steps from the fault to the recovery; steps not reached yet have done=False."""
    metric = inc.get("metric")
    events = sorted(audit, key=lambda e: _as_dt(e.get("time")) or datetime.min)
    steps: list[dict[str, Any]] = []
    if experiment:
        steps.append(
            _step(
                "fault",
                "Fault injected",
                experiment.get("start"),
                f"feature flag {experiment.get('flag')} = {experiment.get('variant', 'on')} "
                f"(scenario {experiment.get('scenario', '?')})",
            )
        )
    z = inc.get("zscore")
    zs = f", z-score {z:.1f}" if isinstance(z, int | float) else ""
    steps.append(
        _step(
            "detected",
            "Anomaly detected",
            inc.get("created_at"),
            f"{plain_metric(metric)} {format_value(metric, inc.get('value'))} against a "
            f"normal {format_value(metric, inc.get('baseline_mean'))}{zs}",
        )
    )
    analysed = next(
        (
            e
            for e in events
            if e.get("action") == "incident.update"
            and "report" in ((e.get("details") or {}).get("fields") or [])
        ),
        None,
    )
    analysed_at = (analysed or {}).get("time") or (
        inc.get("updated_at") if inc.get("report") else None
    )
    has_report = bool(inc.get("report"))
    steps.append(
        _step(
            "evidence",
            "Evidence gathered",
            analysed_at,
            "metrics, traces, logs and the dependency graph read from the four databases",
            done=has_report,
        )
    )
    steps.append(
        _step(
            "report",
            "AI report written",
            analysed_at,
            "offline fallback (no LLM available)"
            if inc.get("offline_report")
            else f"by {inc.get('llm_model') or 'the LLM'}",
            done=has_report,
        )
    )
    acts = inc.get("actions") or []
    waiting = [a for a in acts if a.get("mode") == "operator"]
    steps.append(
        _step(
            "proposed",
            "Fix proposed",
            analysed_at,
            "; ".join(f"{action_words(a.get('kind'))} ({a.get('mode')})" for a in waiting)
            or "no operator action needed",
            done=bool(acts),
        )
    )
    decision = next(
        (
            e
            for e in events
            if e.get("action") == "action.transition"
            and (e.get("details") or {}).get("to") in ("approved", "rejected")
        ),
        None,
    )
    if decision:
        verdict = decision["details"]["to"]
        act = next((a for a in acts if a.get("id") == decision["details"].get("action_id")), {})
        steps.append(
            _step(
                "decided",
                "Approved" if verdict == "approved" else "Rejected",
                decision.get("time"),
                f"{action_words(act.get('kind'))}, by {decision.get('actor', '?')}",
            )
        )
        done_event = next(
            (
                e
                for e in events
                if e.get("action") == "action.transition"
                and (e.get("details") or {}).get("action_id")
                == decision["details"].get("action_id")
                and (e.get("details") or {}).get("to") in ("done", "manual", "failed")
            ),
            None,
        )
        if done_event:
            steps.append(
                _step(
                    "executed",
                    "Fix applied" if done_event["details"]["to"] == "done" else "Fix not applied",
                    done_event.get("time"),
                    act.get("result") or done_event["details"]["to"],
                )
            )
    else:
        steps.append(
            _step("decided", "Waiting for an operator", None, "approve or reject below", done=False)
        )
    resolved = next(
        (
            e
            for e in events
            if e.get("action") == "incident.update"
            and (e.get("details") or {}).get("status") == "resolved"
        ),
        None,
    )
    if recovered_at is not None:
        steps.append(
            _step("recovered", "Service recovered", recovered_at, "KPI back to its normal level")
        )
    elif resolved:
        steps.append(
            _step(
                "recovered", "Incident closed", resolved.get("time"), f"by {resolved.get('actor')}"
            )
        )
    else:
        steps.append(_step("recovered", "Recovery", None, "not yet", done=False))
    return steps


def durations(steps: list[dict[str, Any]]) -> list[str | None]:
    """Time since the previous dated step, e.g. '+42 s', for each step (None if unknown)."""
    out: list[str | None] = []
    prev: datetime | None = None
    for s in steps:
        t = s.get("time") if s.get("done") else None
        if t is None or prev is None:
            out.append(None)
        else:
            sec = max(0, int((t - prev).total_seconds()))
            out.append(
                "same moment"
                if sec == 0
                else f"+{sec} s"
                if sec < 120
                else f"+{sec // 60} min {sec % 60} s"
            )
        if t is not None:
            prev = t
    return out


def recovery_time(
    inc: dict[str, Any], kpis: list[dict[str, Any]], after: datetime | None, sigmas: float = 3.0
) -> datetime | None:
    """End of the first window after `after` whose metric is back near the baseline."""
    if after is None:
        return None
    metric = inc.get("metric")
    mean, sigma = inc.get("baseline_mean"), inc.get("baseline_sigma")
    if not isinstance(mean, int | float) or not isinstance(sigma, int | float):
        return None
    limit = mean + sigmas * sigma
    for k in sorted(kpis, key=lambda r: _as_dt(r.get("window_start")) or datetime.min):
        start = _as_dt(k.get("window_start"))
        value = k.get(metric)
        if start is None or start < after or not isinstance(value, int | float):
            continue
        if (value <= limit) if not _drop(inc) else (value >= mean - sigmas * sigma):
            return _as_dt(k.get("window_end")) or start
    return None


def _drop(inc: dict[str, Any]) -> bool:
    v, m = inc.get("value"), inc.get("baseline_mean")
    return isinstance(v, int | float) and isinstance(m, int | float) and v < m


# ------------------------------------------------------------------ evidence
DB = {
    "mongodb": ("MongoDB", "#2e7d32"),
    "redis": ("Redis", "#c62828"),
    "neo4j": ("Neo4j", "#1565c0"),
    "elasticsearch": ("Elasticsearch", "#ef6c00"),
}


def badge(db: str) -> str:
    """Streamlit coloured-text badge naming the database."""
    name = DB.get(db, (db, ""))[0]
    colour = {"mongodb": "green", "redis": "red", "neo4j": "blue", "elasticsearch": "orange"}.get(
        db, "gray"
    )
    return f":{colour}-badge[{name}]"


def _n(x: Any) -> int:
    return len(x) if isinstance(x, list) else 0


def _failed(x: Any) -> bool:
    return isinstance(x, dict) and "error" in x


def evidence_items(inc: dict[str, Any], ev: dict[str, Any]) -> list[dict[str, Any]]:
    """Each piece of evidence: the database it came from, what it says, and its rows."""
    metric = inc.get("metric")
    items: list[dict[str, Any]] = [
        {
            "db": "redis",
            "title": "Live KPI series",
            "text": f"the detector scored the latest 30-second window of {inc.get('service')} "
            f"against its last hour, kept in Redis: {plain_metric(metric)} "
            f"{format_value(metric, inc.get('value'))}",
            "rows": None,
        }
    ]

    def add(db: str, key: str, title: str, describe) -> None:
        data = ev.get(key)
        if _failed(data):
            items.append({"db": db, "title": title, "text": "source unavailable", "rows": None})
        elif _n(data):
            try:
                text = describe(data)
            except (KeyError, TypeError, ValueError, IndexError):
                text = f"{len(data)} rows"
            items.append({"db": db, "title": title, "text": text, "rows": data})
        else:
            items.append({"db": db, "title": title, "text": "nothing found", "rows": None})

    col = {"error_rate": "err_rate"}.get(metric or "", metric or "")

    def worst(d: list[dict]) -> str:
        vals = [r.get(col) for r in d if isinstance(r.get(col), int | float)]
        if not vals:
            return f"{len(d)} windows of 30 s"
        return f"{len(d)} windows of 30 s; highest {plain_metric(metric)} " + format_value(
            metric, max(vals)
        )

    add("mongodb", "kpi_history", "KPI history (last 30 min)", worst)
    add(
        "mongodb",
        "error_spans",
        "Failed requests (traces)",
        lambda d: (
            f"{len(d)} failed spans, e.g. `{d[0].get('name', '?')}`"
            + (f": {d[0].get('msg')}" if d[0].get("msg") else "")
        ),
    )

    def slowest(d: list[dict]) -> str:
        # Long-lived streams (e.g. flagd's EventStream, 10 min) are not slow requests.
        real = [r for r in d if (r.get("ms") or 0) < 60_000] or d
        top = max(real, key=lambda r: r.get("ms") or 0)
        return f"slowest `{top.get('name', '?')}` took " + format_value("p95_ms", top.get("ms"))

    add("mongodb", "slowest_spans", "Slowest requests (traces)", slowest)
    add(
        "elasticsearch",
        "top_error_logs",
        "Most frequent error logs",
        lambda d: (
            f"{len(d)} distinct messages, top ({d[0].get('count', '?')}×): "
            f"“{str(d[0].get('message', d[0]))[:120]}”"
        ),
    )
    add(
        "elasticsearch",
        "recent_logs",
        "Recent warnings and errors",
        lambda d: f"{len(d)} log lines in the window",
    )
    neighbours = ev.get("neighbours")
    if isinstance(neighbours, dict) and not _failed(neighbours):
        callers = [
            x.get("service", x) if isinstance(x, dict) else x
            for x in neighbours.get("callers") or []
        ]
        callees = [
            x.get("service", x) if isinstance(x, dict) else x
            for x in neighbours.get("callees") or []
        ]
        items.append(
            {
                "db": "neo4j",
                "title": "Direct neighbours",
                "text": f"called by {', '.join(map(str, callers)) or 'nobody'}; calls "
                f"{', '.join(map(str, callees)) or 'nothing'}",
                "rows": None,
            }
        )
    else:
        add("neo4j", "neighbours", "Direct neighbours", lambda d: f"{len(d)} neighbours")
    add(
        "neo4j",
        "upstream_impact",
        "Who is affected upstream",
        lambda d: ", ".join(
            str(x.get("service", x)) if isinstance(x, dict) else str(x) for x in d[:8]
        ),
    )
    add(
        "neo4j",
        "dependencies",
        "Databases and queues it uses",
        lambda d: ", ".join(
            str(x.get("dependency", x)) if isinstance(x, dict) else str(x) for x in d
        ),
    )
    items.append(
        {
            "db": "mongodb",
            "title": "Incident record and audit trail",
            "text": "the incident, the AI report, the actions and every decision are stored in "
            "MongoDB (incidents, audit)",
            "rows": None,
        }
    )
    return items


# ------------------------------------------------------------------ report sections
_HEADING = re.compile(r"^#{1,6}\s+(.*)$")
SECTION_KIND = (
    ("hypotheses", ("cause", "hypothes", "why", "explanation")),
    ("actions", ("recommend", "action", "next step", "remediation", "mitigation", "fix")),
    ("facts", ("summary", "impact", "evidence", "timeline", "observ", "fact", "what happened")),
)


def section_kind(title: str) -> str:
    t = title.lower()
    for kind, words in SECTION_KIND:
        if any(w in t for w in words):
            return kind
    return "facts"


def split_report(report: str | None) -> dict[str, str]:
    """Group the report's Markdown sections into facts / hypotheses / actions."""
    out = {"facts": [], "hypotheses": [], "actions": []}
    if not report:
        return {k: "" for k in out}
    title, buf = None, []

    def flush() -> None:
        body = "\n".join(buf).strip().strip("-").strip()
        if not body:
            return
        kind = section_kind(title or "summary")
        out[kind].append(f"**{title}**\n\n{body}" if title else body)

    for line in report.splitlines():
        m = _HEADING.match(line)
        if m:
            flush()
            title, buf = m.group(1).strip(" *#"), []
        else:
            buf.append(line)
    flush()
    return {k: "\n\n".join(v) for k, v in out.items()}
