"""Sentinel Streamlit dashboard (placeholder pages)."""

from __future__ import annotations

import streamlit as st

st.set_page_config(page_title="Sentinel", layout="wide")


def page_overview() -> None:
    st.title("Overview")
    st.info("TODO: global health, incident counts, ingestion rates per topic.")


def page_services() -> None:
    st.title("Services")
    st.info("TODO: current state per service from Redis, history from MongoDB.")


def page_dependency_graph() -> None:
    st.title("Dependency graph")
    st.info("TODO: service graph from Neo4j.")


def page_incidents() -> None:
    st.title("Incidents")
    st.info("TODO: incidents, LLM reports and actions awaiting operator approval.")


PAGES = {
    "Overview": page_overview,
    "Services": page_services,
    "Dependency graph": page_dependency_graph,
    "Incidents": page_incidents,
}

choice = st.sidebar.radio("Sentinel", list(PAGES))
PAGES[choice]()
