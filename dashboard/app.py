"""Sentinel Streamlit dashboard."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import altair as alt
import pandas as pd
import streamlit as st

from analysis.actions import recent_notifications
from common.config import get_settings
from common.connectivity import OK, check_all
from dashboard import auth, view
from storage import mongodb, neo4j_store, redis_store

st.set_page_config(page_title="Sentinel", page_icon="🛰️", layout="wide")
if "auth" not in st.session_state:
    st.session_state.auth = auth.AuthState()
AUTH: auth.AuthState = st.session_state.auth
CACHE_S = 10
LIVE_EVERY_S = 10
CONSUMERS = ("metrics-consumer", "traces-consumer", "logs-consumer")


def safe(fn, *args, default=None, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        st.warning(f"{getattr(fn, '__module__', '')}.{fn.__name__} unavailable: {exc}")
        return default


@st.cache_data(ttl=60)
def connection_problems() -> list[str]:
    """One message per database the dashboard cannot use (cached for a minute)."""
    return [r.message() for r in check_all(["mongodb", "redis", "neo4j"]) if r.status != OK]


@st.cache_data(ttl=CACHE_S)
def heartbeats() -> dict[str, dict]:
    return redis_store.get_heartbeats()


@st.cache_data(ttl=CACHE_S)
def latest_kpis() -> list[dict]:
    return mongodb.get_latest_kpis()


@st.cache_data(ttl=CACHE_S)
def services() -> list[str]:
    return redis_store.list_services()


@st.cache_data(ttl=CACHE_S)
def kpi_series(service: str) -> list[dict]:
    return redis_store.get_kpi_series(service, 240)


@st.cache_data(ttl=30)
def service_graph(minutes: int) -> dict:
    return neo4j_store.get_service_graph(minutes)


@st.cache_data(ttl=CACHE_S)
def notifications() -> list[dict]:
    return recent_notifications(redis_store.get_client(), 10)


@st.cache_data(ttl=CACHE_S)
def incidents(status: str | None) -> list[dict]:
    return mongodb.list_incidents(100, status=status)


@st.cache_data(ttl=CACHE_S)
def audit(incident_id: str) -> list[dict]:
    return mongodb.list_audit(50, target=incident_id)


# ----------------------------------------------------------------- pages
def page_overview() -> None:
    st.title("Overview")
    hb = safe(heartbeats, default={}) or {}
    now_s = time.time()
    states = {name: view.consumer_state(hb.get(name), now_s) for name in CONSUMERS}
    rows = safe(incidents, None, default=[]) or []
    active = [inc for inc in view.sort_incidents(rows) if inc.get("status") != "resolved"]
    waiting = view.pending_operator_actions(rows)

    if all(state == "up" for state in states.values()) and not active:
        st.success("Pipeline healthy: all consumers up, no active incident.")
    elif active:
        st.error(f"{len(active)} active incident(s): see the Incidents page.")
    else:
        st.warning("Pipeline degraded: a consumer has no recent heartbeat.")

    parts = []
    for name in CONSUMERS:
        stats = hb.get(name) or {}
        state = states[name]
        if state == "up":
            age = now_s - float(stats.get("time", 0))
            detail = f"{stats.get('messages', 0)} msgs, {age:.0f} s ago"
        else:
            detail = "heartbeat older than 120 s" if state == "stale" else "no heartbeat"
        icon = {"up": "🟢", "stale": "🟠"}.get(state, "🔴")
        parts.append(f"{icon} **{name}** {state} ({detail})")
    st.markdown(" &nbsp;·&nbsp; ".join(parts))
    c1, c2 = st.columns(2)
    c1.metric("Active incidents", len(active), border=True)
    c2.metric("Actions awaiting an operator", waiting, border=True)

    if active:
        st.subheader("Active incidents")
        for inc in active[:5]:
            st.markdown(view.incident_title(inc))

    notes = safe(notifications, default=[]) or []
    if notes:
        st.subheader("Notifications")
        for n in notes[:5]:
            st.markdown(
                f"`{view.clock(datetime.fromtimestamp(float(n.get('time', 0)), UTC))}` "
                f"**{n.get('service')}** {n.get('metric')}: {n.get('text')}"
            )

    st.subheader("Latest 30 s window per service")
    rows = safe(latest_kpis, default=[]) or []
    if rows:
        df = pd.DataFrame(rows)[
            ["service", "window_start", "calls", "request_rate", "error_rate", "p95_ms", "p99_ms"]
        ]
        df["window_start"] = pd.to_datetime(df["window_start"], utc=True).dt.strftime("%H:%M:%S")
        st.dataframe(
            df.style.format(
                {
                    "calls": "{:.0f}",
                    "request_rate": "{:.2f}",
                    "error_rate": "{:.1%}",
                    "p95_ms": "{:.1f}",
                    "p99_ms": "{:.1f}",
                },
                na_rep="-",
            ).map(
                lambda v: "color: red" if isinstance(v, float) and v > 0 else "",
                subset=["error_rate"],
            ),
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No KPI windows in the last 10 minutes.")


def _chart(
    df: pd.DataFrame, columns: list[str], title: str, markers: pd.DataFrame, fmt: str = ""
) -> alt.LayerChart | alt.Chart:
    long = df.reset_index().melt("window_start", value_vars=columns, var_name="series")
    line = (
        alt.Chart(long, title=title)
        .mark_line(point=len(df) < 40)
        .encode(
            x=alt.X(
                "window_start:T",
                title="UTC",
                scale=alt.Scale(type="utc"),
                axis=alt.Axis(format="%H:%M"),
            ),
            y=alt.Y("value:Q", title=None, axis=alt.Axis(format=fmt)),
            color=alt.Color(
                "series:N",
                legend=alt.Legend(orient="bottom", title=None) if len(columns) > 1 else None,
            ),
            tooltip=["window_start:T", "series:N", alt.Tooltip("value:Q", format=fmt or ".2f")],
        )
    )
    if markers.empty:
        return line
    rules = (
        alt.Chart(markers)
        .mark_rule(color="red", strokeDash=[4, 3])
        .encode(
            x=alt.X("time:T", scale=alt.Scale(type="utc")),
            tooltip=[alt.Tooltip("time:T", title="incident", format="%H:%M:%S"), "label:N"],
        )
    )
    return line + rules


def page_services() -> None:
    st.title("Services")
    names = safe(services, default=[]) or []
    if not names:
        st.info("No service seen yet.")
        return
    service = st.selectbox("Service", names, key="service")
    series = safe(kpi_series, service, default=[]) or []
    if not series:
        st.info("No KPI windows for this service.")
        return
    df = pd.DataFrame(series)
    df["window_start"] = pd.to_datetime(df["window_start"], utc=True)
    df = df.set_index("window_start")
    service_incidents = safe(mongodb.list_incidents, 20, service=service, default=[]) or []
    markers = pd.DataFrame(view.incident_markers(service_incidents, service))
    if not markers.empty:
        markers["time"] = pd.to_datetime(markers["time"], utc=True)
        markers = markers[markers["time"] >= df.index.min()]
    st.caption(
        f"{len(df)} windows of 30 s (last 2 h, from Redis)"
        + (f"; red dashed lines = {len(markers)} incident(s)" if not markers.empty else "")
    )
    c1, c2, c3 = st.columns(3)
    c1.altair_chart(
        _chart(df, ["request_rate"], "Requests/s", markers, fmt=",.2~f"), width="stretch"
    )
    c2.altair_chart(_chart(df, ["error_rate"], "Error rate", markers, fmt=".0%"), width="stretch")
    c3.altair_chart(
        _chart(df, ["p50_ms", "p95_ms", "p99_ms"], "Latency (ms)", markers, fmt=",.0f"),
        width="stretch",
    )
    if service_incidents:
        with st.expander(f"Incidents of {service} ({len(service_incidents)})"):
            for inc in view.sort_incidents(service_incidents):
                st.markdown(view.incident_title(inc))
    with st.expander("Upstream / downstream (Neo4j)"):
        st.write(
            "Called by (affected if it fails):", safe(neo4j_store.get_upstream, service, default=[])
        )
        st.write("Calls:", safe(neo4j_store.get_downstream, service, default=[]))
        st.write("Uses:", safe(neo4j_store.get_dependencies, service, default=[]))


def _dot(graph: dict) -> str:
    lines = ["digraph G {", "rankdir=LR;", 'node [shape=box, style="rounded"];']
    for e in graph.get("edges", []):
        errors = e.get("errors") or 0
        color = "red" if errors else "gray40"
        lines.append(
            f'"{e["caller"]}" -> "{e["callee"]}" [label="{e.get("calls", 0)}", color={color}];'
        )
    for d in graph.get("dependencies", []):
        lines.append(f'"{d["dependency"]}" [shape=cylinder];')
        lines.append(f'"{d["service"]}" -> "{d["dependency"]}" [style=dashed];')
    lines.append("}")
    return "\n".join(lines)


def page_dependency_graph() -> None:
    st.title("Dependency graph")
    minutes = st.slider("Active in the last (minutes)", 5, 240, 60, step=5)
    graph = safe(service_graph, minutes, default={}) or {}
    if not graph.get("edges"):
        st.info("No active edges yet.")
        return
    st.graphviz_chart(_dot(graph), width="stretch")
    st.caption("Edge label = cumulative calls; red = the edge has seen errors.")
    st.dataframe(pd.DataFrame(graph["edges"]), width="stretch", hide_index=True)


def _detection(inc: dict) -> None:
    metric = inc.get("metric")
    st.markdown(
        f"Value **{view.format_value(metric, inc.get('value'))}** · baseline mean "
        f"**{view.format_value(metric, inc.get('baseline_mean'))}** · detected by "
        f"**{view.detection_label(inc)}** · window {view.clock(inc.get('window_start'))[:8]}"
        f"–{view.clock(inc.get('window_end'))}"
    )
    line = view.trust_line(inc)
    if line:
        st.markdown(line)


def _actions(inc: dict) -> None:
    acts = inc.get("actions") or []
    if not acts:
        return
    st.markdown("**Actions**")
    if not AUTH.is_operator and any(
        a.get("mode") == "operator" and a.get("status", "proposed") == "proposed" for a in acts
    ):
        st.caption("Read-only: sign in as operator (sidebar) to approve or reject.")
    for act in acts:
        status = act.get("status", "proposed")
        c1, c2, c3 = st.columns([5, 2, 2], vertical_alignment="center")
        c1.markdown(
            f"{view.ACTION_ICON.get(status, '•')} **{act['kind']}** "
            f"({act['mode']}, {status}): {act['reason']}"
        )
        if act.get("decided_by"):
            c1.caption(f"Decided by {act['decided_by']}")
        if act.get("result"):
            c1.caption(f"Result: {act['result']}")
        if auth.can_decide(AUTH, act):
            if c2.button(
                "Approve", key=f"ok-{inc['id']}-{act['id']}", type="primary", width="stretch"
            ):
                _decide(inc, act, "approved")
            if c3.button("Reject", key=f"no-{inc['id']}-{act['id']}", width="stretch"):
                _decide(inc, act, "rejected")


def page_incidents() -> None:
    st.title("Incidents")
    status = st.selectbox(
        "Status",
        ["all", "open", "analyzing", "action_proposed", "resolved"],
        index=0,
        key="incident-status",
    )
    if AUTH.is_operator:
        _resolve_all_control()
    rows = safe(incidents, None if status == "all" else status, default=[]) or []
    if not rows:
        st.info("No incidents.")
        return
    rows = view.sort_incidents(rows)
    first_active = next((i for i, inc in enumerate(rows) if inc.get("status") != "resolved"), None)
    for i, inc in enumerate(rows):
        title = view.incident_title(inc, with_age=False)
        with st.expander(title, expanded=i == first_active):
            _detection(inc)
            if inc.get("report"):
                st.markdown(
                    "**AI report**"
                    + (
                        " (offline fallback: LLM unavailable)"
                        if inc.get("offline_report")
                        else f" ({inc.get('llm_model') or 'LLM'})"
                    )
                )
                with st.container(border=True):
                    st.markdown(view.demote_headings(inc["report"]))
            else:
                st.info("Analysis pending: the analyzer picks up open incidents every 20 s.")
            _actions(inc)
            if (
                AUTH.is_operator
                and inc.get("status") != "resolved"
                and st.button("Mark resolved", key=f"res-{inc['id']}")
            ):
                auth.resolve(AUTH, mongodb, inc["id"])
                incidents.clear()
                st.rerun()
            if st.toggle("Show audit trail", key=f"audit-{inc['id']}"):
                events = safe(audit, inc["id"], default=[]) or []
                if events:
                    st.markdown("\n".join(f"- {view.audit_line(e)}" for e in reversed(events)))
                else:
                    st.caption("No audit event for this incident.")


def _unresolved() -> list[dict]:
    # Read fresh (not cached) and beyond the 100 shown, so nothing is missed.
    return [
        inc
        for status in auth.BULK_RESOLVABLE
        for inc in mongodb.list_incidents(1000, status=status)
    ]


def _resolve_all_control() -> None:
    with st.popover("Resolve all…", help="Start the demo from an empty page."):
        pending = safe(_unresolved, default=[]) or []
        targets = auth.resolvable(pending)
        if not targets:
            st.caption("Nothing to resolve.")
            return
        st.write(
            f"Mark **{len(targets)}** open or action-proposed incident(s) as resolved. Each one "
            f"is recorded in the audit trail as {AUTH.actor}; incidents being analyzed are "
            "left alone."
        )
        if st.button(f"Resolve {len(targets)} incident(s)", type="primary"):
            done = auth.resolve_all(AUTH, mongodb, targets)
            incidents.clear()
            st.toast(f"Resolved {done} incident(s)")
            st.rerun()


def _decide(inc: dict, act: dict, decision: str) -> None:
    # One atomic update of this action only (storage decide_action): if someone else
    # decided it first, nothing is overwritten and the operator is told.
    if auth.decide(AUTH, mongodb, inc["id"], act, decision):
        st.toast(
            "Approved: the analyzer runs it within 20 s" if decision == "approved" else "Rejected"
        )
    else:
        st.toast("Already decided by someone else: refreshed")
    incidents.clear()
    st.rerun()


def sidebar_login() -> None:
    operator_password = get_settings().operator_password
    with st.sidebar:
        st.divider()
        if AUTH.is_operator:
            st.caption(f"Signed in: **{AUTH.actor}**")
            if st.button("Sign out"):
                auth.logout(AUTH)
                st.rerun()
            return
        if not auth.login_enabled(operator_password):
            st.caption("Read-only dashboard (operator login disabled).")
            return
        with st.form("operator-login", clear_on_submit=True):
            st.caption("Viewer (read-only). Operators sign in to decide actions.")
            name = st.text_input("Your name")
            password = st.text_input("Operator password", type="password")
            if st.form_submit_button("Sign in as operator"):
                msg = auth.login(AUTH, name, password, operator_password)
                if AUTH.is_operator:
                    st.rerun()
                st.error(msg)


PAGES = {
    "Overview": page_overview,
    "Services": page_services,
    "Dependency graph": page_dependency_graph,
    "Incidents": page_incidents,
}

choice = st.sidebar.radio("Sentinel", list(PAGES))
live = st.sidebar.toggle(
    f"Live (refresh every {LIVE_EVERY_S} s)",
    key="live",
    help="Re-reads the databases on a timer; useful during the demo.",
)
if st.sidebar.button("Refresh now"):
    st.cache_data.clear()
sidebar_login()
for problem in connection_problems():
    st.error(problem)
st.fragment(PAGES[choice], run_every=LIVE_EVERY_S if live else None)()
