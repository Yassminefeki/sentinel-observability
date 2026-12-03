"""Neo4j: the service graph.

(:Service {name, first_seen, last_seen})
(:Dependency {key, name, type})                      type: database | messaging
(:Service)-[:CALLS {calls, errors, duration_ms_sum, first_seen, last_seen, last_error}]->(:Service)
(:Service)-[:USES  {same properties}]->(:Dependency)
Timestamps are Neo4j datetimes (UTC). Counters are cumulative since the edge was created.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from neo4j import Driver, GraphDatabase

from common.config import get_settings

CONSTRAINTS = [
    "CREATE CONSTRAINT service_name IF NOT EXISTS FOR (s:Service) REQUIRE s.name IS UNIQUE",
    "CREATE CONSTRAINT dependency_key IF NOT EXISTS FOR (d:Dependency) REQUIRE d.key IS UNIQUE",
]

UPSERT_SERVICES = """
UNWIND $rows AS row
MERGE (s:Service {name: row.name})
  ON CREATE SET s.first_seen = datetime({epochMillis: toInteger(row.last_seen * 1000)})
SET s.last_seen = datetime({epochMillis: toInteger(row.last_seen * 1000)})
"""

UPSERT_EDGES = """
UNWIND $rows AS row
MERGE (a:Service {name: row.caller})
MERGE (b:Service {name: row.callee})
MERGE (a)-[r:CALLS]->(b)
  ON CREATE SET r.calls = 0, r.errors = 0, r.duration_ms_sum = 0.0,
                r.first_seen = datetime({epochMillis: toInteger(row.last_seen * 1000)})
SET r.calls = r.calls + row.calls,
    r.errors = r.errors + row.errors,
    r.duration_ms_sum = r.duration_ms_sum + row.duration_ms_sum,
    r.last_seen = datetime({epochMillis: toInteger(row.last_seen * 1000)}),
    r.last_error = CASE WHEN row.last_error IS NULL THEN r.last_error
                        ELSE datetime({epochMillis: toInteger(row.last_error * 1000)}) END
"""

UPSERT_DEPS = """
UNWIND $rows AS row
MERGE (s:Service {name: row.service})
MERGE (d:Dependency {key: row.key})
  ON CREATE SET d.name = row.name, d.type = row.type
MERGE (s)-[r:USES]->(d)
  ON CREATE SET r.calls = 0, r.errors = 0, r.duration_ms_sum = 0.0,
                r.first_seen = datetime({epochMillis: toInteger(row.last_seen * 1000)})
SET r.calls = r.calls + row.calls,
    r.errors = r.errors + row.errors,
    r.duration_ms_sum = r.duration_ms_sum + row.duration_ms_sum,
    r.last_seen = datetime({epochMillis: toInteger(row.last_seen * 1000)}),
    r.last_error = CASE WHEN row.last_error IS NULL THEN r.last_error
                        ELSE datetime({epochMillis: toInteger(row.last_error * 1000)}) END
"""


@lru_cache(maxsize=1)
def get_driver() -> Driver:
    s = get_settings()
    return GraphDatabase.driver(s.neo4j_uri, auth=(s.neo4j_user, s.neo4j_password))


def _run(query: str, **params) -> list[dict]:
    records, _, _ = get_driver().execute_query(query, params, database_="neo4j")
    return [r.data() for r in records]


def ensure_schema() -> None:
    for c in CONSTRAINTS:
        _run(c)


def write_graph(services: list[dict], edges: list[dict], deps: list[dict]) -> None:
    if services:
        _run(UPSERT_SERVICES, rows=services)
    if edges:
        _run(UPSERT_EDGES, rows=edges)
    if deps:
        _run(UPSERT_DEPS, rows=deps)


# ------------------------------------------------------------------- reads
def _depth(depth: int) -> int:
    return max(1, min(int(depth), 6))  # variable-length bounds cannot be query parameters


def get_dependency_graph(active_minutes: int = 60) -> list[dict[str, Any]]:
    """Active CALLS edges: [{caller, callee, calls, errors, avg_ms}]."""
    return get_service_graph(active_minutes)["edges"]


def get_service_graph(active_minutes: int = 60) -> dict:
    """Nodes and edges seen in the last `active_minutes`, for the dashboard graph page."""
    since = "datetime() - duration({minutes: $m})"
    nodes = _run(
        f"MATCH (s:Service) WHERE s.last_seen >= {since} RETURN s.name AS name ORDER BY name",
        m=active_minutes,
    )
    edges = _run(
        f"""MATCH (a:Service)-[r:CALLS]->(b:Service) WHERE r.last_seen >= {since}
            RETURN a.name AS caller, b.name AS callee, r.calls AS calls, r.errors AS errors,
                   r.duration_ms_sum / r.calls AS avg_ms ORDER BY caller, callee""",
        m=active_minutes,
    )
    deps = _run(
        f"""MATCH (s:Service)-[r:USES]->(d:Dependency) WHERE r.last_seen >= {since}
            RETURN s.name AS service, d.name AS dependency, d.type AS type, r.calls AS calls,
                   r.errors AS errors ORDER BY service""",
        m=active_minutes,
    )
    return {"services": [n["name"] for n in nodes], "edges": edges, "dependencies": deps}


def get_downstream(service: str, depth: int = 3) -> list[dict]:
    """Services that `service` calls, directly or indirectly, with the hop distance."""
    return _run(
        f"""MATCH p = (s:Service {{name: $service}})-[:CALLS*1..{_depth(depth)}]->(d:Service)
            WHERE d <> s
            RETURN d.name AS service, min(length(p)) AS hops ORDER BY hops, service""",
        service=service,
    )


def get_upstream(service: str, depth: int = 3) -> list[dict]:
    """Services that call `service`, directly or indirectly: who is affected if it fails."""
    return _run(
        f"""MATCH p = (u:Service)-[:CALLS*1..{_depth(depth)}]->(s:Service {{name: $service}})
            WHERE u <> s
            RETURN u.name AS service, min(length(p)) AS hops ORDER BY hops, service""",
        service=service,
    )


def get_dependencies(service: str) -> list[dict]:
    return _run(
        """MATCH (s:Service {name: $service})-[r:USES]->(d:Dependency)
           RETURN d.name AS name, d.type AS type, r.calls AS calls, r.errors AS errors,
                  toString(r.last_seen) AS last_seen""",
        service=service,
    )


def get_neighbours(service: str) -> dict:
    """Direct callers and callees with edge stats, for the evidence builder."""
    callers = _run(
        """MATCH (u:Service)-[r:CALLS]->(s:Service {name: $service})
           RETURN u.name AS service, r.calls AS calls, r.errors AS errors,
                  toString(r.last_error) AS last_error""",
        service=service,
    )
    callees = _run(
        """MATCH (s:Service {name: $service})-[r:CALLS]->(d:Service)
           RETURN d.name AS service, r.calls AS calls, r.errors AS errors,
                  toString(r.last_error) AS last_error""",
        service=service,
    )
    return {"callers": callers, "callees": callees}


def get_silent_services(silence_minutes: int = 3, lookback_minutes: int = 60) -> list[dict]:
    """Services seen in the last `lookback_minutes` but silent for `silence_minutes` or more.

    `active_callers` lists callers still sending spans: a silent service whose callers are
    active is probably down (its callers keep trying), not just idle.
    """
    return _run(
        """MATCH (s:Service)
           WHERE s.last_seen < datetime() - duration({minutes: $silence})
             AND s.last_seen >= datetime() - duration({minutes: $lookback})
           OPTIONAL MATCH (c:Service)-[:CALLS]->(s)
           WHERE c.last_seen >= datetime() - duration({minutes: $silence})
           RETURN s.name AS service, toString(s.last_seen) AS last_seen,
                  duration.inSeconds(s.last_seen, datetime()).seconds AS silent_s,
                  collect(DISTINCT c.name) AS active_callers
           ORDER BY size(active_callers) DESC, silent_s DESC""",
        silence=silence_minutes,
        lookback=lookback_minutes,
    )
