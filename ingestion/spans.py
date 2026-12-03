"""Span flattening and service-graph building (pure logic, no I/O)."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from ingestion.otlp import (
    attrs_to_dict,
    jsonable,
    nanos,
    nanos_to_dt,
    service_name,
    span_kind,
    status_code,
)

# attributes copied to top-level span fields when present
PROMOTED = {
    "http.request.method": "http_method",
    "http.method": "http_method",
    "http.response.status_code": "http_status",
    "http.status_code": "http_status",
    "http.route": "http_route",
    "rpc.service": "rpc_service",
    "rpc.method": "rpc_method",
    "db.system": "db_system",
    "db.system.name": "db_system",
    "messaging.system": "messaging_system",
    "peer.service": "peer_service",
}


def iter_spans(payload: dict) -> Iterator[dict]:
    """Yield one flat document per span of an ExportTraceServiceRequest."""
    for rs in payload.get("resourceSpans", []) or []:
        res = attrs_to_dict((rs.get("resource") or {}).get("attributes"))
        service = service_name(res)
        for ss in rs.get("scopeSpans", []) or []:
            scope = (ss.get("scope") or {}).get("name", "")
            for sp in ss.get("spans", []) or []:
                start_ns = nanos(sp.get("startTimeUnixNano"))
                end_ns = nanos(sp.get("endTimeUnixNano"))
                attrs = attrs_to_dict(sp.get("attributes"))
                status = sp.get("status") or {}
                doc: dict[str, Any] = {
                    "trace_id": sp.get("traceId", ""),
                    "span_id": sp.get("spanId", ""),
                    "parent_span_id": sp.get("parentSpanId", "") or None,
                    "service": service,
                    "name": sp.get("name", ""),
                    "kind": span_kind(sp.get("kind", 0)),
                    "start": nanos_to_dt(start_ns),
                    "end": nanos_to_dt(end_ns),
                    "duration_ms": max(0.0, (end_ns - start_ns) / 1e6),
                    "status_code": status_code(status.get("code", 0)),
                    "status_message": status.get("message") or None,
                    "scope": scope,
                    "attributes": jsonable(attrs),
                    "resource": jsonable(res),
                    "events": [
                        {
                            "name": e.get("name", ""),
                            "time": nanos_to_dt(e.get("timeUnixNano")),
                            "attributes": jsonable(attrs_to_dict(e.get("attributes"))),
                        }
                        for e in (sp.get("events") or [])[:20]
                    ],
                }
                for src, dst in PROMOTED.items():
                    if src in attrs and dst not in doc:
                        doc[dst] = attrs[src]
                yield doc


@dataclass
class EdgeStats:
    calls: int = 0
    errors: int = 0
    duration_ms_sum: float = 0.0
    last_seen: float = 0.0
    last_error: float | None = None


@dataclass
class ServiceGraph:
    """Builds service -> service CALLS edges from parent/child spans.

    A child span usually reaches Kafka before its parent (spans are exported when they
    end), so children whose parent is unknown wait in `pending` for up to `pending_ttl_s`.
    """

    cache_size: int = 100_000
    pending_ttl_s: float = 60.0
    span_service: OrderedDict = field(default_factory=OrderedDict)
    pending: dict[str, list[tuple[str, bool, float, float]]] = field(default_factory=dict)
    edges: dict[tuple[str, str], EdgeStats] = field(default_factory=dict)
    deps: dict[tuple[str, str, str], EdgeStats] = field(default_factory=dict)
    services: dict[str, float] = field(default_factory=dict)
    dropped_pending: int = 0

    def add(self, span: dict, now: float | None = None) -> None:
        now = time.time() if now is None else now
        service = span["service"]
        self.services[service] = now
        is_error = span["status_code"] == "ERROR"

        self.span_service[span["span_id"]] = service
        self.span_service.move_to_end(span["span_id"])
        while len(self.span_service) > self.cache_size:
            self.span_service.popitem(last=False)

        # children that were waiting for this span
        for child_service, child_err, dur, _ in self.pending.pop(span["span_id"], []):
            self._edge(service, child_service, child_err, dur, now)

        parent = span.get("parent_span_id")
        if parent:
            parent_service = self.span_service.get(parent)
            if parent_service is not None:
                self._edge(parent_service, service, is_error, span["duration_ms"], now)
            else:
                self.pending.setdefault(parent, []).append(
                    (service, is_error, span["duration_ms"], now)
                )

        dep = self._dependency(span)
        if dep is not None:
            key = (service, dep[0], dep[1])
            st = self.deps.setdefault(key, EdgeStats())
            self._bump(st, is_error, span["duration_ms"], now)

    @staticmethod
    def _dependency(span: dict) -> tuple[str, str] | None:
        """(name, type) of an external dependency called by a CLIENT/PRODUCER span."""
        if span["kind"] not in ("CLIENT", "PRODUCER"):
            return None
        if span.get("db_system"):
            return str(span["db_system"]), "database"
        if span["kind"] == "PRODUCER" and span.get("messaging_system"):
            return str(span["messaging_system"]), "messaging"
        return None

    @staticmethod
    def _bump(st: EdgeStats, is_error: bool, dur: float, now: float) -> None:
        st.calls += 1
        st.duration_ms_sum += dur
        st.last_seen = now
        if is_error:
            st.errors += 1
            st.last_error = now

    def _edge(self, caller: str, callee: str, is_error: bool, dur: float, now: float) -> None:
        if caller == callee:
            return
        self._bump(self.edges.setdefault((caller, callee), EdgeStats()), is_error, dur, now)

    def expire_pending(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        for parent in [
            p for p, items in self.pending.items() if now - items[0][3] > self.pending_ttl_s
        ]:
            self.dropped_pending += len(self.pending.pop(parent))

    def drain(self) -> tuple[list[dict], list[dict], list[dict]]:
        """Return and reset accumulated (services, edges, dependencies) as Neo4j parameters."""
        services = [{"name": s, "last_seen": ts} for s, ts in self.services.items()]
        edges = [
            {
                "caller": a,
                "callee": b,
                "calls": st.calls,
                "errors": st.errors,
                "duration_ms_sum": st.duration_ms_sum,
                "last_seen": st.last_seen,
                "last_error": st.last_error,
            }
            for (a, b), st in self.edges.items()
        ]
        deps = [
            {
                "service": s,
                "name": n,
                "type": t,
                "key": f"{t}:{n}",
                "calls": st.calls,
                "errors": st.errors,
                "duration_ms_sum": st.duration_ms_sum,
                "last_seen": st.last_seen,
                "last_error": st.last_error,
            }
            for (s, n, t), st in self.deps.items()
        ]
        self.services, self.edges, self.deps = {}, {}, {}
        return services, edges, deps
