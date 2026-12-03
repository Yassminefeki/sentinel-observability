"""Neo4j access: service dependency graph built from spans."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Any

from neo4j import Driver, GraphDatabase

from common.config import get_settings

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def get_driver() -> Driver:
    s = get_settings()
    return GraphDatabase.driver(s.neo4j_uri, auth=(s.neo4j_user, s.neo4j_password))


def upsert_service_edges(spans: list[dict[str, Any]]) -> None:
    # TODO: resolve parent/child spans across services and
    # MERGE (a:Service {name})-[r:CALLS]->(b:Service {name}) SET r.count = r.count + 1
    log.debug("TODO upsert edges from %d spans", len(spans))


def get_dependency_graph() -> list[dict[str, Any]]:
    # TODO: MATCH (a:Service)-[r:CALLS]->(b:Service) RETURN a.name, b.name, r.count
    return []
