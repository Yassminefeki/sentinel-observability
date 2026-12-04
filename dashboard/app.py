"""Sentinel Streamlit dashboard: the whole project explained from its live data."""

from __future__ import annotations

import html
from datetime import UTC, datetime, timedelta

import altair as alt
import pandas as pd
import streamlit as st

from analysis import evidence_builder, graph_tools
from analysis.actions import recent_notifications
from common.config import get_settings
from common.connectivity import OK, check_all
from dashboard import auth, pipeline, story, view
from storage import mongodb, neo4j_store, redis_store

st.set_page_config(page_title="Sentinel", page_icon="🛰️", layout="wide")
if "auth" not in st.session_state:
    st.session_state.auth = auth.AuthState()
AUTH: auth.AuthState = st.session_state.auth
CACHE_S = 10
LIVE_EVERY_S = 10
G = view.GLOSSARY

CSS = """
<style>
.pipe {display:flex; align-items:center; gap:2px; flex-wrap:nowrap; margin:0.4rem 0 1rem;
  overflow-x:auto}
.pipe .arrow {color:#9e9e9e; font-size:1.1rem; padding:0 1px}
.pipe .stack {display:flex; flex-direction:column; gap:4px}
.pipe .card {border:2px solid var(--c); border-radius:8px; padding:4px 7px; min-width:92px;
  background:color-mix(in srgb, var(--c) 8%, transparent); line-height:1.25}
.pipe .card .name {font-weight:700; font-size:0.9rem}
.pipe .card .state {color:var(--c); font-weight:700; font-size:0.8rem}
.pipe .card .num, .pipe .card .age {font-size:0.75rem; opacity:0.85}
.pipe .stack .card {min-width:110px; padding:2px 7px}
.tl {border-left:3px solid #bdbdbd; margin-left:8px; padding-left:16px}
.tl .step {position:relative; margin-bottom:12px}
.tl .step::before {content:""; position:absolute; left:-25px; top:4px; width:14px; height:14px;
  border-radius:50%; background:var(--c); border:2px solid white}
.tl .step .lbl {font-weight:700} .tl .step .when {opacity:0.75; font-size:0.85rem}
.tl .step .dur {font-size:0.75rem; background:#eceff1; color:#37474f; border-radius:8px;
  padding:0 6px; margin-left:6px}
.tl .step.todo {opacity:0.45}
.chips span {display:inline-block; margin:2px 4px 2px 0; padding:1px 8px; border-radius:10px;
  border:1px solid var(--c); color:var(--c); font-size:0.85rem}
</style>
"""
DEMO_CSS = """
<style>
[data-testid="stMainBlockContainer"] [data-testid="stMarkdownContainer"] p,
[data-testid="stMainBlockContainer"] li {font-size:1.12rem}
[data-testid="stMetricLabel"] p {font-size:0.95rem !important; white-space:nowrap}
[data-testid="stMetricValue"], [data-testid="stMetricValue"] * {font-size:2.6rem !important;
  line-height:1.1}
h1 {font-size:2.4rem !important}
.pipe .card .name {font-size:0.98rem} .pipe .card .state {font-size:0.9rem}
.pipe .card .num, .pipe .card .age {font-size:0.8rem}
</style>
"""


def demo() -> bool:
    return bool(st.session_state.get("demo"))


def safe(fn, *args, default=None, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        st.warning(f"{getattr(fn, '__name__', 'source')} unavailable: {type(exc).__name__}")
        return default


# ----------------------------------------------------------------- cached reads
@st.cache_data(ttl=60)
def connection_problems() -> list[str]:
    """One message per database the dashboard cannot use (cached for a minute)."""
    return [
        view.redact(r.message()) for r in check_all(["mongodb", "redis", "neo4j"]) if r.status != OK
    ]


@st.cache_data(ttl=CACHE_S, show_spinner="Checking every stage of the pipeline…")
def stages() -> tuple[list[dict], str]:
    return pipeline.pipeline_status()


@st.cache_data(ttl=CACHE_S, show_spinner=False)
def latest_kpis() -> list[dict]:
    return mongodb.get_latest_kpis()


@st.cache_data(ttl=CACHE_S, show_spinner=False)
def services() -> list[str]:
    return redis_store.list_services()


@st.cache_data(ttl=CACHE_S, show_spinner=False)
def redis_latest_all(names: tuple[str, ...]) -> dict[str, dict]:
    """Latest KPI hash of every service in one Redis round trip (same keys as get_latest_kpi)."""
    pipe = redis_store.get_client().pipeline(transaction=False)
    for n in names:
        pipe.hgetall(f"sentinel:kpi:latest:{n}")
    return dict(zip(names, pipe.execute(), strict=True))


@st.cache_data(ttl=CACHE_S, show_spinner=False)
def kpi_series(service: str) -> list[dict]:
    return redis_store.get_kpi_series(service, 240)


@st.cache_data(ttl=30, show_spinner="Reading the service graph from Neo4j…")
def service_graph(minutes: int) -> dict:
    return neo4j_store.get_service_graph(minutes)


@st.cache_data(ttl=CACHE_S, show_spinner=False)
def notifications() -> list[dict]:
    return recent_notifications(redis_store.get_client(), 10)


@st.cache_data(ttl=CACHE_S, show_spinner=False)
def incidents(status: str | None) -> list[dict]:
    return mongodb.list_incidents(100, status=status)


@st.cache_data(ttl=CACHE_S, show_spinner=False)
def service_incidents(service: str) -> list[dict]:
    return mongodb.list_incidents(30, service=service)


@st.cache_data(ttl=CACHE_S, show_spinner=False)
def audit(incident_id: str) -> list[dict]:
    return mongodb.list_audit(50, target=incident_id)


@st.cache_data(ttl=60)
def experiments_around(day: str) -> list[dict]:
    start = datetime.fromisoformat(day)
    return mongodb.list_experiments(
        since=start - timedelta(hours=1), until=start + timedelta(days=1)
    )


@st.cache_data(ttl=120, show_spinner="Gathering the evidence from the four databases…")
def evidence(incident_id: str) -> dict:
    inc = mongodb.get_incident(incident_id) or {}
    return evidence_builder.build_evidence(inc)


@st.cache_data(ttl=CACHE_S, show_spinner=False)
def kpis_after(service: str, since_iso: str) -> list[dict]:
    since = datetime.fromisoformat(since_iso)
    minutes = int((datetime.now(UTC) - since).total_seconds() // 60) + 2
    return mongodb.get_kpi_history(service, minutes=min(max(minutes, 5), 240))


def clear_caches() -> None:
    st.cache_data.clear()


def tip(term: str) -> str:
    return G.get(term, "")


# ----------------------------------------------------------------- overview
def _card(s: dict) -> str:
    colour = view.health_colour(s["state"])
    num = s["number"]
    num_text = f"{num} {s['unit']}" if isinstance(num, str) else view.count_words(num, s["unit"])
    return (
        f'<div class="card" style="--c:{colour}" title="{html.escape(s["detail"])}">'
        f'<div class="name">{html.escape(s["label"])}</div>'
        f'<div class="state">{view.health_word(s["state"])}</div>'
        f'<div class="num">{html.escape(num_text)}</div>'
        f'<div class="age">{view.age_words(s["age_s"])}</div></div>'
    )


def pipeline_strip(rows: list[dict]) -> str:
    by = {s["key"]: s for s in rows}
    arrow = '<div class="arrow">➜</div>'
    parts = [_card(by[k]) for k in ("demo", "collector", "kafka", "consumers") if k in by]
    dbs = [_card(by[k]) for k in ("mongodb", "redis", "neo4j", "elasticsearch") if k in by]
    tail = [_card(by[k]) for k in ("detector", "analyzer", "actions") if k in by]
    body = arrow.join(parts) + arrow + f'<div class="stack">{"".join(dbs)}</div>' + arrow
    return f'<div class="pipe">{body}{arrow.join(tail)}</div>'


def page_overview() -> None:
    st.title("How Sentinel works, live")
    st.markdown(view.SENTENCE)
    rows, source = safe(stages, default=([], "none")) or ([], "none")
    if rows:
        st.html(pipeline_strip(rows))
        bad = [s for s in rows if s["state"] != "ok"]
        if bad:
            st.warning(
                "Needs attention: "
                + ", ".join(f"{s['label']} ({view.health_word(s['state'])})" for s in bad)
            )
        if not demo():
            st.caption(
                "Hover a box to see what it does. Each box shows its state, one number and its "
                "last sign of life. "
                + (
                    "Source: storage.status (Nour)."
                    if source == "storage.status"
                    else "Computed by the dashboard (Nour's pipeline_status() not available yet)."
                )
            )
    now = datetime.now(UTC)
    latest = safe(latest_kpis, default=[]) or []
    all_inc = safe(incidents, None, default=[]) or []
    active = view.recent_active(all_inc, now)
    health = {
        k["service"]: view.service_health(k, active, now)
        for k in latest
        if k["service"] not in view.NOT_SERVICES
    }
    counts = {h: sum(1 for v in health.values() if v == h) for h in ("healthy", "degraded", "down")}
    last = max((view._as_dt(i.get("created_at")) for i in all_inc), default=None)
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric(
        "🟢 Healthy services",
        counts["healthy"],
        border=True,
        help="No recent incident and under 5 % errors in the last 30 s window.",
    )
    c2.metric(
        "🟠 Degraded",
        counts["degraded"],
        border=True,
        help="An incident in the last 15 minutes, or 5 % errors or more.",
    )
    c3.metric(
        "🔴 Down", counts["down"], border=True, help="Used to send telemetry, silent for 3 minutes."
    )
    c4.metric(
        "Active incidents",
        len(active),
        border=True,
        help="Not resolved and raised in the last 15 minutes.",
    )
    c5.metric(
        "Since last detection",
        view.ago(last, now).removesuffix(" ago") if last else "none",
        border=True,
        help="Time since the detector last raised an incident.",
    )
    if health:
        chips = "".join(
            f'<span style="--c:{view.health_colour(h)}">{view.HEALTH[h][0]} {html.escape(s)}</span>'
            for s, h in sorted(health.items(), key=lambda kv: (kv[1] == "healthy", kv[0]))
        )
        st.html(f'<div class="chips">{chips}</div>')
    older = [i for i in all_inc if i.get("status") != "resolved"]
    if active:
        st.subheader("What is wrong right now")
        for inc in view.sort_incidents(active)[:5]:
            c1, c2 = st.columns([6, 1], vertical_alignment="center")
            c1.markdown(view.incident_summary(inc, now))
            if c2.button("Open story", key=f"open-{inc['id']}"):
                st.session_state.incident = inc["id"]
                st.session_state.goto = "Incident story"
                st.rerun(scope="app")
    elif len(older) > len(active):
        st.caption(
            f"{len(older) - len(active)} older incident(s) are still unresolved (Incident story "
            "page; operators can resolve them all at once)."
        )
    else:
        st.success("Nothing wrong right now: every service is within its normal range.")
    if demo():
        return
    notes = safe(notifications, default=[]) or []
    if notes:
        with st.expander("Latest notifications (Redis)"):
            for n in notes[:5]:
                st.markdown(
                    f"`{view.clock(datetime.fromtimestamp(float(n.get('time', 0)), UTC))}` "
                    f"**{n.get('service')}** {view.plain_metric(n.get('metric'))}: {n.get('text')}"
                )
    if latest:
        with st.expander("Latest 30-second window of every service (MongoDB)"):
            st.dataframe(_kpi_table(latest), width="stretch", hide_index=True)


def _kpi_table(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    out = pd.DataFrame(
        {
            "Service": df["service"],
            "Window (UTC)": pd.to_datetime(df["window_start"], utc=True).dt.strftime("%H:%M:%S"),
            "Requests": df["calls"].round(0),
            "Requests/s": df["request_rate"].round(2),
            "Errors (%)": (df["error_rate"] * 100).round(1),
            "p95 latency (ms)": df["p95_ms"].round(0),
        }
    )
    return out.sort_values("Service")


# ----------------------------------------------------------------- services
def _shade(service_rows: list[dict], start: pd.Timestamp) -> pd.DataFrame:
    """One band per incident: its anomalous window, stretched to when its fix was applied."""
    spans = []
    for inc in service_rows:
        a = view._as_dt(inc.get("window_start")) or view._as_dt(inc.get("created_at"))
        if a is None:
            continue
        b = (view._as_dt(inc.get("window_end")) or a) + timedelta(seconds=60)
        for act in inc.get("actions") or []:
            if act.get("mode") == "operator" and act.get("status") == "done":
                b = max(b, view._as_dt(act.get("finished_at")) or b)
        b = min(b, a + timedelta(minutes=30))
        if b >= start:
            spans.append(
                {"start": a, "end": b, "what": f"{view.plain_metric(inc.get('metric'))} incident"}
            )
    df = pd.DataFrame(spans)
    if not df.empty:
        df["start"] = pd.to_datetime(df["start"], utc=True)
        df["end"] = pd.to_datetime(df["end"], utc=True)
    return df


def _chart(
    df: pd.DataFrame,
    columns: dict[str, str],
    title: str,
    shade: pd.DataFrame,
    fmt: str,
    domain: list[float] | None = None,
):
    long = df.reset_index().rename(columns=columns)
    long = long.melt("window_start", value_vars=list(columns.values()), var_name="series")
    x = alt.X(
        "window_start:T",
        title="time (UTC)",
        scale=alt.Scale(type="utc"),
        axis=alt.Axis(format="%H:%M"),
    )
    line = (
        alt.Chart(long, title=title)
        .mark_line()
        .encode(
            x=x,
            y=alt.Y(
                "value:Q",
                title=None,
                axis=alt.Axis(format=fmt),
                scale=alt.Scale(domain=domain, clamp=True) if domain else alt.Undefined,
            ),
            color=alt.Color(
                "series:N",
                legend=alt.Legend(orient="bottom", title=None) if len(columns) > 1 else None,
            ),
            tooltip=[
                alt.Tooltip("window_start:T", title="window", format="%H:%M:%S"),
                alt.Tooltip("series:N", title="measure"),
                alt.Tooltip("value:Q", title="value", format=fmt or ".2f"),
            ],
        )
    )
    if shade.empty:
        return line
    rect = (
        alt.Chart(shade)
        .mark_rect(color="#c62828", opacity=0.15)
        .encode(
            x=alt.X("start:T", scale=alt.Scale(type="utc")),
            x2="end:T",
            tooltip=[
                alt.Tooltip("what:N", title="incident"),
                alt.Tooltip("start:T", title="from", format="%H:%M:%S"),
                alt.Tooltip("end:T", title="to", format="%H:%M:%S"),
            ],
        )
    )
    return rect + line


def page_services() -> None:
    st.title("Services")
    st.markdown(
        "Every service of the shop, its state right now (read from **Redis**, refreshed every "
        "30 s), and its last two hours. Red bands = incident periods."
    )
    names = [n for n in (safe(services, default=[]) or []) if n not in view.NOT_SERVICES]
    if not names:
        st.info("No service seen yet.")
        return
    now = datetime.now(UTC)
    active = view.recent_active(safe(incidents, None, default=[]) or [], now)
    latest = safe(redis_latest_all, tuple(names), default={}) or {}
    hidden = [n for n in names if not view.seen_within(latest.get(n), now, 3600)]
    names = [n for n in names if n not in hidden]
    if hidden:
        st.caption(
            f"Not shown: {', '.join(hidden)} (no telemetry in the last hour: test services or "
            "parts of the demo not started in minimal mode)."
        )
    states = {}
    for n in names:
        k = latest.get(n) or {}
        states[n] = (view.service_health(k | {"service": n}, active, now), k)
    cols = st.columns(4)
    for i, n in enumerate(sorted(names, key=lambda n: (states[n][0] == "healthy", n))):
        h, k = states[n]
        with cols[i % 4].container(border=True):
            st.markdown(f"**{n}** &nbsp; {view.health_word(h)}")
            if k:
                st.caption(
                    f"{view.format_value('request_rate', _f(k.get('request_rate')))} · "
                    f"{view.format_value('error_rate', _f(k.get('error_rate')))} errors · "
                    f"p95 {view.format_value('p95_ms', _f(k.get('p95_ms')))}"
                )
    default = st.session_state.get("service")
    service = st.selectbox(
        "Look closer at",
        sorted(names),
        index=sorted(names).index(default) if default in names else 0,
        key="service",
    )
    series = safe(kpi_series, service, default=[]) or []
    if not series:
        st.info("No 30-second window for this service yet.")
        return
    df = pd.DataFrame(series)
    df["window_start"] = pd.to_datetime(df["window_start"], utc=True)
    df = df.set_index("window_start").sort_index()
    df["error_pct"] = df["error_rate"].astype(float)
    rows = safe(service_incidents, service, default=[]) or []
    shade = _shade(rows, df.index.min())
    c1, c2, c3 = st.columns(3)
    c1.altair_chart(
        _chart(df, {"request_rate": "requests/s"}, "Traffic (requests per second)", shade, ",.2~f"),
        width="stretch",
    )
    c2.altair_chart(
        _chart(df, {"error_pct": "errors"}, "Errors (% of requests)", shade, ".0%", [0, 1]),
        width="stretch",
    )
    c3.altair_chart(
        _chart(
            df,
            {"p50_ms": "median", "p95_ms": "p95", "p99_ms": "p99"},
            "Latency (milliseconds)",
            shade,
            ",.0f",
        ),
        width="stretch",
    )
    st.caption(
        f"{len(df)} windows of 30 s. p95 = {G['p95']} Red band = from the start of an incident "
        "to the moment its fix was applied."
    )
    if rows and not demo():
        with st.expander(f"Incidents of {service} ({len(rows)})"):
            for inc in view.sort_incidents(rows)[:15]:
                st.markdown(view.incident_title(inc))


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------- dependency graph
def _dot(graph: dict, health: dict[str, str], focus: str | None, impacted: dict[str, int]) -> str:
    lines = [
        "digraph G {",
        "rankdir=LR; bgcolor=transparent;",
        'node [shape=box, style="rounded,filled", fontname="Helvetica", fillcolor="#e8f5e9"];',
        'edge [color="#9e9e9e", fontname="Helvetica", fontsize=10];',
    ]
    names = set(graph.get("services") or [])
    for e in graph.get("edges", []):
        names |= {e["caller"], e["callee"]}
    for n in sorted(names - graph_tools.IGNORED):
        h = health.get(n, "unknown")
        fill = {"healthy": "#e8f5e9", "degraded": "#fff3e0", "down": "#ffebee"}.get(h, "#f5f5f5")
        label = f"{n}\\n{view.HEALTH.get(h, view.HEALTH['unknown'])[1]}"
        attrs = [f'label="{label}"', f'fillcolor="{fill}"', f'color="{view.health_colour(h)}"']
        if n in impacted:
            attrs += [
                'fillcolor="#ffccbc"',
                'color="#d84315"',
                "penwidth=2",
                f'xlabel="hop {impacted[n]}"',
            ]
        if n == focus:
            attrs += ['color="#b71c1c"', "penwidth=4", 'fillcolor="#ef9a9a"']
        lines.append(f'"{n}" [{", ".join(attrs)}];')
    for e in graph.get("edges", []):
        if e["caller"] in graph_tools.IGNORED or e["callee"] in graph_tools.IGNORED:
            continue
        hot = e["callee"] == focus or (e["callee"] in impacted and e["caller"] in impacted)
        colour = "#d84315" if hot else ("#e57373" if e.get("errors") else "#9e9e9e")
        lines.append(
            f'"{e["caller"]}" -> "{e["callee"]}" [color="{colour}"'
            + (", penwidth=2" if hot else "")
            + "];"
        )
    for d in graph.get("dependencies", []):
        if d["service"] in graph_tools.IGNORED:
            continue
        lines.append(f'"{d["dependency"]}" [shape=cylinder, fillcolor="#e3f2fd", color="#1565c0"];')
        lines.append(f'"{d["service"]}" -> "{d["dependency"]}" [style=dashed, color="#90caf9"];')
    lines.append("}")
    return "\n".join(lines)


def page_dependency_graph() -> None:
    st.title("Dependency graph")
    st.markdown(
        "Which service calls which, built in **Neo4j** from the traces. Box colour = health "
        "right now; cylinders = databases and queues. Pick a service to see its **blast radius**.",
        help=G["blast radius"],
    )
    minutes = 60 if demo() else st.slider("Calls seen in the last (minutes)", 5, 240, 60, step=5)
    graph = safe(service_graph, minutes, default={}) or {}
    if not graph.get("edges"):
        st.info("No calls seen in this period yet.")
        return
    now = datetime.now(UTC)
    active = view.recent_active(safe(incidents, None, default=[]) or [], now)
    health = {
        k["service"]: view.service_health(k, active, now)
        for k in (safe(latest_kpis, default=[]) or [])
    }
    names = sorted(
        ({e["caller"] for e in graph["edges"]} | {e["callee"] for e in graph["edges"]})
        - graph_tools.IGNORED
    )
    affected = next(
        (i["service"] for i in view.sort_incidents(active) if i["service"] in names), None
    )
    options = ["(none)", *names]
    wanted = st.session_state.pop("focus", None)
    if wanted in names:
        st.session_state.whatif = wanted
    elif st.session_state.get("whatif") not in options:
        st.session_state.whatif = affected or "(none)"
    choice = st.selectbox(
        "What if this service fails?", options, key="whatif", help=G["blast radius"]
    )
    focus = None if choice == "(none)" else choice
    impacted: dict[str, int] = {}
    if focus:
        w = graph_tools.what_if(focus, graph["edges"])
        impacted = {i.service: i.hops for i in w.impacted}
        users = (
            ", ".join("the browser" if e == "frontend-web" else e for e in w.entry_points) or "none"
        )
        c1, c2, c3 = st.columns(3)
        c1.metric("Services affected", len(impacted), border=True, help=G["blast radius"])
        c2.metric(
            "Seen by users on",
            users,
            border=True,
            help="Entry points: services nobody calls, so the users hit them directly.",
        )
        c3.metric("Not affected (it calls them)", len(w.downstream_unaffected), border=True)
        if affected and focus == affected:
            st.caption(f"{focus} has an active incident: highlighted in dark red.")
    st.graphviz_chart(_dot(graph, health, focus, impacted), width="stretch")
    if focus and impacted and not demo():
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Service": i.service,
                        "Distance (hops)": i.hops,
                        "Its calls that reach the failure (%)": round(i.share_of_calls * 100),
                        "Users call it directly": "yes" if i.entry_point else "",
                    }
                    for i in graph_tools.what_if(focus, graph["edges"]).impacted
                ]
            ),
            width="stretch",
            hide_index=True,
        )


# ----------------------------------------------------------------- incident story
def _timeline_html(steps: list[dict], durs: list[str | None]) -> str:
    out = ['<div class="tl">']
    for s, d in zip(steps, durs, strict=True):
        colour = "#2e7d32" if s["done"] else "#bdbdbd"
        if s["key"] == "detected":
            colour = "#c62828"
        if s["key"] in ("decided",) and s["label"] == "Rejected":
            colour = "#ef6c00"
        when = view.clock(s["time"]) if s.get("time") and s["done"] else "pending"
        dur = f'<span class="dur">{html.escape(d)}</span>' if d else ""
        out.append(
            f'<div class="step{"" if s["done"] else " todo"}" style="--c:{colour}">'
            f'<span class="lbl">{html.escape(s["label"])}</span>{dur}<br>'
            f'<span class="when">{when}</span><br>{html.escape(s["detail"])}</div>'
        )
    out.append("</div>")
    return "".join(out)


def _incident_choice(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    rows = view.sort_incidents(rows)
    ids = [r["id"] for r in rows]
    want = st.session_state.get("incident")
    idx = ids.index(want) if want in ids else 0
    pick = st.selectbox(
        "Incident",
        ids,
        index=idx,
        format_func=lambda i: view.incident_title(
            next(r for r in rows if r["id"] == i), with_age=False
        ).replace("**", ""),
    )
    st.session_state.incident = pick
    return next(r for r in rows if r["id"] == pick)


def page_incident() -> None:
    st.title("Incident story")
    c1, c2 = st.columns([1, 3], vertical_alignment="bottom")
    scope = c1.selectbox(
        "Show",
        ["Active and recent", "All", "Resolved"],
        key="incident-scope",
        help="Active = not resolved; recent = last 2 hours.",
    )
    if AUTH.is_operator:
        with c2:
            _resolve_all_control()
    rows = safe(incidents, None, default=[]) or []
    now = datetime.now(UTC)
    if scope == "Active and recent":
        rows = [
            r
            for r in rows
            if r.get("status") != "resolved"
            or (now - (view._as_dt(r.get("created_at")) or now)).total_seconds() < 7200
        ]
    elif scope == "Resolved":
        rows = [r for r in rows if r.get("status") == "resolved"]
    inc = _incident_choice(rows)
    if inc is None:
        st.success("No incident to show: every service is within its normal range.")
        return
    status = inc.get("status") or "open"
    box = {"resolved": st.success, "action_proposed": st.warning}.get(status, st.error)
    box(view.incident_summary(inc, now))

    events = safe(audit, inc["id"], default=[]) or []
    created = view._as_dt(inc.get("created_at")) or now
    exps = safe(experiments_around, created.date().isoformat(), default=[]) or []
    exp = story.matching_experiment(inc, exps)
    steps = story.timeline(inc, list(reversed(events)) if events else [], exp)
    applied = next((s["time"] for s in steps if s["key"] == "executed" and s["done"]), None)
    if applied:
        kpis = safe(kpis_after, inc["service"], applied.isoformat(), default=[]) or []
        rec = story.recovery_time(inc, kpis, applied)
        if rec:
            steps = story.timeline(inc, list(reversed(events)), exp, recovered_at=rec)

    left, right = st.columns([2, 3])
    with left:
        st.subheader(
            "What happened", help="Each step with the time it took since the previous one."
        )
        st.html(_timeline_html(steps, story.durations(steps)))
    with right:
        st.subheader(
            "Why we think so",
            help="The evidence the analyzer gathered, and the database each piece comes from.",
        )
        ev = safe(evidence, inc["id"], default={}) or {}
        for item in story.evidence_items(inc, ev):
            st.markdown(f"{story.badge(item['db'])} **{item['title']}**: {item['text']}")
            if item["rows"] and not demo() and isinstance(item["rows"], list):
                with st.expander("show the rows", expanded=False):
                    st.dataframe(
                        pd.DataFrame(item["rows"]).head(30), width="stretch", hide_index=True
                    )

    st.subheader("AI report", help="Written by the LLM from the evidence above only.")
    line = view.trust_sentence(inc)
    if line:
        st.markdown(line, help=G["trust score"])
    if inc.get("detection_confidence"):
        st.caption(
            f"Detection confidence: **{inc['detection_confidence']}** "
            f"({view.detection_label(inc)}). {G['detection confidence']}"
        )
    report = inc.get("report")
    if not report:
        st.info("Analysis pending: the analyzer picks up new incidents every 20 s.")
    else:
        if inc.get("offline_report"):
            st.caption("Offline fallback report: the LLM was not available for this incident.")
        else:
            st.caption(f"Model: {inc.get('llm_model') or 'LLM'}")
        parts = story.split_report(report)
        t1, t2, t3, t4 = st.tabs(
            [
                "What we observed (facts)",
                "What probably caused it (hypotheses)",
                "What to do",
                "Full report",
            ]
        )
        t1.markdown(view.demote_headings(parts["facts"]) or "_No factual section._")
        t2.markdown(view.demote_headings(parts["hypotheses"]) or "_No hypothesis given._")
        t3.markdown(view.demote_headings(parts["actions"]) or "_No recommendation given._")
        t4.markdown(view.demote_headings(report))

    _actions(inc)
    if (
        AUTH.is_operator
        and status != "resolved"
        and st.button("Mark resolved", key=f"res-{inc['id']}")
    ):
        auth.resolve(AUTH, mongodb, inc["id"])
        clear_caches()
        st.rerun(scope="app")
    if not demo() and st.toggle("Show the audit trail (MongoDB)", key=f"audit-{inc['id']}"):
        if events:
            st.markdown("\n".join(f"- {view.audit_line(e)}" for e in reversed(events)))
        else:
            st.caption("No audit event for this incident.")


def _actions(inc: dict) -> None:
    acts = inc.get("actions") or []
    if not acts:
        return
    st.subheader("Proposed fixes")
    waiting = [
        a for a in acts if a.get("mode") == "operator" and a.get("status", "proposed") == "proposed"
    ]
    if waiting and not AUTH.is_operator:
        st.caption("Read-only: an operator signs in (sidebar) to approve or reject.")
    for act in acts:
        if demo() and act.get("mode") == "automatic":
            continue
        status = act.get("status", "proposed")
        c1, c2, c3 = st.columns([5, 2, 2], vertical_alignment="center")
        who = "needs an operator" if act.get("mode") == "operator" else "automatic"
        c1.markdown(
            f"{view.ACTION_ICON.get(status, '•')} **{story.action_words(act.get('kind'))}** "
            f"({who}, {status}): {act.get('reason', '')}"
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
            clear_caches()
            st.toast(f"Resolved {done} incident(s)")
            st.rerun(scope="app")


def _decide(inc: dict, act: dict, decision: str) -> None:
    # One atomic update of this action only (storage decide_action): if someone else
    # decided it first, nothing is overwritten and the operator is told.
    if auth.decide(AUTH, mongodb, inc["id"], act, decision):
        st.toast(
            "Approved: the analyzer runs it within 20 s" if decision == "approved" else "Rejected"
        )
    else:
        st.toast("Already decided by someone else: refreshed")
    clear_caches()
    st.rerun(scope="app")


# ----------------------------------------------------------------- sidebar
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
    "Incident story": page_incident,
    "Services": page_services,
    "Dependency graph": page_dependency_graph,
}

st.html(CSS)
st.sidebar.title("🛰️ Sentinel")
# Bookmarkable views for the presentation: ?page=Incident+story&incident=<id>&demo=1
if not st.session_state.get("query_read"):
    st.session_state.query_read = True
    q = st.query_params
    if q.get("page") in PAGES:
        st.session_state.goto = q["page"]
    if q.get("incident"):
        st.session_state.incident = q["incident"]
    if q.get("service"):
        st.session_state.service = q["service"]
    if q.get("focus"):
        st.session_state.focus = q["focus"]
    if q.get("demo") in ("1", "true"):
        st.session_state.demo = True
if "goto" in st.session_state:  # set by a button inside a page, applied before the radio exists
    st.session_state.page = st.session_state.pop("goto")
if st.session_state.get("page") not in PAGES:
    st.session_state.page = "Overview"
choice = st.sidebar.radio("Page", list(PAGES), key="page")
st.sidebar.toggle(
    "Demo mode",
    key="demo",
    help="Larger text, refresh every 10 s, fewer details: for presenting.",
)
if demo():
    st.html(DEMO_CSS)
    live = True
else:
    live = st.sidebar.toggle(
        f"Live (refresh every {LIVE_EVERY_S} s)",
        key="live",
        help="Re-reads the databases on a timer.",
    )
if st.sidebar.button("Refresh now"):
    clear_caches()
with st.sidebar.expander("What do these words mean?"):
    for term, text in G.items():
        st.markdown(f"**{term}**: {text}")
sidebar_login()
for problem in connection_problems():
    st.error(problem)
st.fragment(PAGES[choice], run_every=LIVE_EVERY_S if live else None)()
