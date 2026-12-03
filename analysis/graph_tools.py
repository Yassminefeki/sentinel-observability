"""Graph reasoning on the Neo4j service graph (owner: Nour, cross-task for the analyzer).

Three tools, usable from the analyzer, the dashboard or the command line:

- what_if(service)          idea 3: which services and entry points are hit if it fails,
                            and how much of each caller's traffic goes to the failing part.
- silent_services()         idea 4: services that stopped sending telemetry while their
                            callers are still active (probably down, not idle).
- rank_root_causes(...)     idea 7: among services with open incidents, rank the probable
                            root causes: a failing service whose own callees are healthy
                            and that explains the most failing callers ranks first.

The ranking and the what-if analysis are pure functions over the edge list, so they can be
tested without a database; the `*_live` wrappers read Neo4j / MongoDB.

  python -m analysis.graph_tools what-if payment
  python -m analysis.graph_tools silent
  python -m analysis.graph_tools root-causes --minutes 15
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

Edge = dict[str, Any]  # {"caller", "callee", "calls", "errors", ...} as in get_service_graph

# Infrastructure-like services whose long-lived streams or synthetic traffic distort the graph.
IGNORED = frozenset({"flagd", "load-generator"})


def _index(edges: Iterable[Edge], ignored: frozenset[str] = IGNORED):
    callers: dict[str, dict[str, float]] = defaultdict(dict)  # callee -> {caller: calls}
    callees: dict[str, dict[str, float]] = defaultdict(dict)  # caller -> {callee: calls}
    for e in edges:
        a, b = e["caller"], e["callee"]
        if a in ignored or b in ignored:
            continue
        calls = float(e.get("calls") or 0)
        callers[b][a] = calls
        callees[a][b] = calls
    return callers, callees


# ------------------------------------------------------------------ idea 3: what-if
@dataclass
class Impact:
    service: str
    hops: int  # distance from the failing service (1 = direct caller)
    share_of_calls: float  # fraction of this service's outgoing calls that reach impacted services
    entry_point: bool  # nobody calls it: users hit it directly


@dataclass
class WhatIf:
    failing: str
    impacted: list[Impact] = field(default_factory=list)
    entry_points: list[str] = field(default_factory=list)
    downstream_unaffected: list[str] = field(default_factory=list)


def what_if(service: str, edges: list[Edge], ignored: frozenset[str] = IGNORED) -> WhatIf:
    """Upstream blast radius of `service` failing (pure function)."""
    callers, callees = _index(edges, ignored)
    hops: dict[str, int] = {service: 0}
    queue = deque([service])
    while queue:
        cur = queue.popleft()
        for up in callers.get(cur, {}):
            if up not in hops:
                hops[up] = hops[cur] + 1
                queue.append(up)
    impacted_set = set(hops)
    result = WhatIf(failing=service)
    for s, h in sorted(hops.items(), key=lambda kv: (kv[1], kv[0])):
        if s == service:
            continue
        out = callees.get(s, {})
        total = sum(out.values())
        bad = sum(c for callee, c in out.items() if callee in impacted_set)
        entry = not callers.get(s)
        result.impacted.append(Impact(s, h, round(bad / total, 3) if total else 1.0, entry))
        if entry:
            result.entry_points.append(s)
    seen: set[str] = set()
    queue = deque([service])
    while queue:
        for down in callees.get(queue.popleft(), {}):
            if down not in seen:
                seen.add(down)
                queue.append(down)
    result.downstream_unaffected = sorted(seen - impacted_set)
    return result


# ----------------------------------------------------------- idea 7: root causes
@dataclass
class Candidate:
    service: str
    score: float
    explains: list[str]  # failing services that (transitively) call it
    failing_callees: list[str]  # failing services it calls: if any, it may be a victim
    reason: str


def rank_root_causes(
    failing: dict[str, float], edges: list[Edge], ignored: frozenset[str] = IGNORED
) -> list[Candidate]:
    """Rank failing services (name -> severity, e.g. max |z|) as probable root causes.

    A failure propagates upstream (callers of a broken service fail too). So the root is a
    failing service whose callees are healthy, and the more failing callers it explains, the
    more likely it is the cause. Score = explained callers + 1, divided by (1 + failing
    callees), plus a small tie-break on severity.
    """
    callers, callees = _index(edges, ignored)
    names = [s for s in failing if s not in ignored]
    failing_set = set(names)

    def reach(start: str, graph: dict[str, dict[str, float]]) -> set[str]:
        seen: set[str] = set()
        queue = deque([start])
        while queue:
            for nxt in graph.get(queue.popleft(), {}):
                if nxt not in seen and nxt != start:
                    seen.add(nxt)
                    queue.append(nxt)
        return seen

    out = []
    for s in names:
        explains = sorted(reach(s, callers) & failing_set)
        bad_callees = sorted(reach(s, callees) & failing_set)
        score = (len(explains) + 1) / (1 + len(bad_callees))
        score += min(abs(failing[s]), 100) / 1000  # severity only breaks ties
        if bad_callees:
            reason = f"probably a victim: it depends on failing {', '.join(bad_callees)}"
        elif explains:
            reason = f"healthy dependencies, explains failing callers {', '.join(explains)}"
        else:
            reason = "isolated failure (no failing caller or callee)"
        out.append(Candidate(s, round(score, 3), explains, bad_callees, reason))
    return sorted(out, key=lambda c: (-c.score, c.service))


# ------------------------------------------------------------------ live wrappers
def what_if_live(service: str, active_minutes: int = 60) -> dict:
    from storage import neo4j_store

    return asdict(what_if(service, neo4j_store.get_service_graph(active_minutes)["edges"]))


def silent_services_live(silence_minutes: int = 3, lookback_minutes: int = 60) -> list[dict]:
    from storage import neo4j_store

    return [
        r
        for r in neo4j_store.get_silent_services(silence_minutes, lookback_minutes)
        if r["service"] not in IGNORED
    ]


def failing_from_incidents(minutes: int = 15) -> dict[str, float]:
    """Services with an incident created in the last `minutes` -> max |z-score|."""
    from storage import mongodb

    since = datetime.now(UTC) - timedelta(minutes=minutes)
    failing: dict[str, float] = {}
    for inc in mongodb.incidents_between(since, datetime.now(UTC)):
        z = abs(float(inc.get("zscore") or 0))
        failing[inc["service"]] = max(failing.get(inc["service"], 0.0), z)
    return failing


def root_causes_live(minutes: int = 15, active_minutes: int = 60) -> list[dict]:
    from storage import neo4j_store

    failing = failing_from_incidents(minutes)
    if not failing:
        return []
    edges = neo4j_store.get_service_graph(active_minutes)["edges"]
    return [asdict(c) for c in rank_root_causes(failing, edges)]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("what-if")
    w.add_argument("service")
    s = sub.add_parser("silent")
    s.add_argument("--silence", type=int, default=3, help="minutes without spans")
    r = sub.add_parser("root-causes")
    r.add_argument("--minutes", type=int, default=15, help="incidents of the last N minutes")
    a = ap.parse_args(argv)
    if a.cmd == "what-if":
        res: Any = what_if_live(a.service)
    elif a.cmd == "silent":
        res = silent_services_live(a.silence)
    else:
        res = root_causes_live(a.minutes)
    print(json.dumps(res, indent=2, default=str))


if __name__ == "__main__":
    main()
