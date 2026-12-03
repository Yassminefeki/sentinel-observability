"""Sentinel Streamlit dashboard."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

import pandas as pd
import streamlit as st

from analysis.actions import recent_notifications
from common.config import get_settings
from common.connectivity import OK, check_all
from dashboard import auth
from storage import mongodb, neo4j_store, redis_store

st.set_page_config(page_title="Sentinel", layout="wide")
if "auth" not in st.session_state:
    st.session_state.auth = auth.AuthState()
AUTH: auth.AuthState = st.session_state.auth
CACHE_S = 10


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


# ----------------------------------------------------------------- pages
def page_overview() -> None:
    st.title("Overview")
    hb = safe(heartbeats, default={}) or {}
    cols = st.columns(3)
    consumers = ("metrics-consumer", "traces-consumer", "logs-consumer")
    for col, name in zip(cols, consumers, strict=True):
        stats = hb.get(name)
        if stats:
            age = time.time() - float(stats.get("time", 0))
            col.metric(name, "up", f"{stats.get('messages', 0)} msgs, {age:.0f}s ago")
        else:
            col.metric(name, "DOWN", "no heartbeat for 120 s", delta_color="inverse")

    open_inc = safe(incidents, "open", default=[]) or []
    proposed = safe(incidents, "action_proposed", default=[]) or []
    c1, c2 = st.columns(2)
    c1.metric("Open incidents", len(open_inc))
    waiting = sum(
        1 for inc in proposed for a in inc.get("actions") or []
        if a.get("mode") == "operator" and a.get("status", "proposed") == "proposed"
    )
    c2.metric("Actions awaiting an operator", waiting)

    notes = safe(notifications, default=[]) or []
    if notes:
        st.subheader("Notifications")
        for n in notes:
            when = datetime.fromtimestamp(float(n.get("time", 0)), UTC).strftime("%H:%M:%S")
            st.write(f"`{when}` **{n.get('service')}** {n.get('metric')}: {n.get('text')}")

    st.subheader("Latest 30 s window per service")
    rows = safe(latest_kpis, default=[]) or []
    if rows:
        df = pd.DataFrame(rows)[
            ["service", "window_start", "calls", "request_rate", "error_rate", "p95_ms", "p99_ms"]
        ]
        st.dataframe(
            df.style.format(
                {"calls": "{:.0f}", "request_rate": "{:.2f}", "error_rate": "{:.1%}",
                 "p95_ms": "{:.1f}",
                 "p99_ms": "{:.1f}"},
                na_rep="-",
            ),
            use_container_width=True, hide_index=True,
        )
    else:
        st.info("No KPI windows in the last 10 minutes.")


def page_services() -> None:
    st.title("Services")
    names = safe(services, default=[]) or []
    if not names:
        st.info("No service seen yet.")
        return
    service = st.selectbox("Service", names)
    series = safe(kpi_series, service, default=[]) or []
    if not series:
        st.info("No KPI windows for this service.")
        return
    df = pd.DataFrame(series)
    df["window_start"] = pd.to_datetime(df["window_start"])
    df = df.set_index("window_start")
    st.caption(f"{len(df)} windows of 30 s (last 2 h, from Redis)")
    c1, c2, c3 = st.columns(3)
    c1.subheader("Requests/s")
    c1.line_chart(df["request_rate"])
    c2.subheader("Error rate")
    c2.line_chart(df["error_rate"])
    c3.subheader("Latency (ms)")
    c3.line_chart(df[["p50_ms", "p95_ms", "p99_ms"]])
    with st.expander("Upstream / downstream (Neo4j)"):
        st.write("Called by (affected if it fails):",
                 safe(neo4j_store.get_upstream, service, default=[]))
        st.write("Calls:", safe(neo4j_store.get_downstream, service, default=[]))
        st.write("Uses:", safe(neo4j_store.get_dependencies, service, default=[]))


def _dot(graph: dict) -> str:
    lines = ["digraph G {", "rankdir=LR;", 'node [shape=box, style="rounded"];']
    for e in graph.get("edges", []):
        errors = e.get("errors") or 0
        color = "red" if errors else "gray40"
        lines.append(
            f'"{e["caller"]}" -> "{e["callee"]}" '
            f'[label="{e.get("calls", 0)}", color={color}];'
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
    st.graphviz_chart(_dot(graph), use_container_width=True)
    st.caption("Edge label = cumulative calls; red = the edge has seen errors.")
    st.dataframe(pd.DataFrame(graph["edges"]), use_container_width=True, hide_index=True)


def _fmt_time(value: Any) -> str:
    if isinstance(value, datetime):
        return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")
    return str(value)


def page_incidents() -> None:
    st.title("Incidents")
    status = st.selectbox(
        "Status", ["all", "open", "analyzing", "action_proposed", "resolved"], index=0
    )
    rows = safe(incidents, None if status == "all" else status, default=[]) or []
    if not rows:
        st.info("No incidents.")
        return
    for inc in rows:
        title = (
            f"[{inc.get('status')}] {inc.get('service')} - {inc.get('metric')} = "
            f"{inc.get('value'):.4g} (z={inc.get('zscore')}) - {_fmt_time(inc.get('created_at'))}"
        )
        with st.expander(title):
            if inc.get("report"):
                if inc.get("offline_report"):
                    st.caption("Offline fallback report (LLM unavailable)")
                st.markdown(inc["report"])
            else:
                st.info("Analysis pending.")
            acts = inc.get("actions") or []
            if not AUTH.is_operator and any(
                a.get("mode") == "operator" and a.get("status", "proposed") == "proposed"
                for a in acts
            ):
                st.caption("Read-only: sign in as operator (sidebar) to approve or reject.")
            for act in acts:
                c1, c2, c3 = st.columns([6, 1, 1])
                c1.write(f"**{act['kind']}** ({act['mode']}, {act.get('status', 'proposed')}): "
                         f"{act['reason']}")
                if act.get("decided_by"):
                    c1.caption(f"Decided by {act['decided_by']}")
                if act.get("result"):
                    c1.caption(f"Result: {act['result']}")
                if auth.can_decide(AUTH, act):
                    if c2.button("Approve", key=f"ok-{inc['id']}-{act['id']}"):
                        _decide(inc, act, "approved")
                    if c3.button("Reject", key=f"no-{inc['id']}-{act['id']}"):
                        _decide(inc, act, "rejected")
            if (
                AUTH.is_operator
                and inc.get("status") != "resolved"
                and st.button("Mark resolved", key=f"res-{inc['id']}")
            ):
                auth.resolve(AUTH, mongodb, inc["id"])
                incidents.clear()
                st.rerun()


def _decide(inc: dict, act: dict, decision: str) -> None:
    # One atomic update of this action only (storage decide_action): if someone else
    # decided it first, nothing is overwritten and the operator is told.
    if auth.decide(AUTH, mongodb, inc["id"], act, decision):
        st.toast("Approved: the analyzer runs it within 20 s" if decision == "approved"
                 else "Rejected")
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
if st.sidebar.button("Refresh"):
    st.cache_data.clear()
sidebar_login()
for problem in connection_problems():
    st.error(problem)
PAGES[choice]()
