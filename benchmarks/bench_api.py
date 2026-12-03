"""HTTP benchmark API for the database comparison (E1-E5), run on the data node.

k6 only speaks HTTP, so this API exposes the same operation on each database. Every
experiment uses its own bench_* data (seeded by POST /setup), never the live Sentinel data,
and the API, network path and payloads are identical for every database: differences in
the k6 results come from the databases.

  E1  write one KPI document           POST /e1/{mongodb|redis|neo4j|elasticsearch}
  E2  current state of one service     GET  /e2/{mongodb|redis}?service=
  E3  last N windows of one service    GET  /e3/{mongodb|redis}?service=&windows=120
  E4  upstream services (graph)        GET  /e4/{neo4j|mongodb}?service=&depth=3
  E5  full-text log search             GET  /e5/{elasticsearch|mongodb}?q=

Start (data node):  docker compose -f docker-compose.data.yml --profile bench up -d bench-api
Seed once:          curl -X POST http://<NOUR_TS_IP>:8090/setup
Clean up:           curl -X POST http://<NOUR_TS_IP>:8090/reset
"""

from __future__ import annotations

import json
import random
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio.to_thread
from fastapi import FastAPI, HTTPException, Query
from pymongo import ASCENDING, DESCENDING, TEXT

from storage import elastic, mongodb, neo4j_store, redis_store

SEED = 42
N_SERVICES = 50  # E2/E3: services with a KPI history
N_WINDOWS = 240  # E3: 2 h of 30 s windows per service
GRAPH_LAYERS, GRAPH_WIDTH, GRAPH_FANOUT = 6, 40, 3  # E4: 240-node layered call graph
N_LOGS = 50_000  # E5
WRITE_KEYS = 1000  # E1 Redis keys are overwritten in a ring so memory stays bounded

ES_LOGS, ES_WRITES = "bench-logs", "bench-writes"
WORDS = (
    "payment checkout cart order shipping currency email product catalog recommendation ad "
    "timeout refused retry declined invalid token connection reset upstream latency slow "
    "database query cache miss hit user session request response success failure error "
    "warning kafka consumer producer queue lag memory leak cpu throttled gateway proxy"
).split()
RARE = ["quasar", "zephyr", "obsidian", "nebula", "halcyon"]  # rare terms for E5 queries


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # sync endpoints run in a thread pool; size it for 100 concurrent k6 users
    anyio.to_thread.current_default_thread_limiter().total_tokens = 128
    yield


app = FastAPI(title="Sentinel benchmark API", lifespan=_lifespan)
_lock = threading.Lock()


def _svc(i: int) -> str:
    return f"bench-svc-{i:03d}"


def _kpi(service: str, start: datetime, rng: random.Random) -> dict[str, Any]:
    calls = rng.randint(20, 400)
    return {
        "service": service,
        "window_start": start,
        "window_end": start + timedelta(seconds=30),
        "window_s": 30,
        "basis": "requests",
        "calls": calls,
        "errors": rng.randint(0, 5),
        "request_rate": calls / 30,
        "error_rate": rng.random() * 0.02,
        "avg_ms": rng.uniform(1, 80),
        "p50_ms": rng.uniform(1, 50),
        "p95_ms": rng.uniform(20, 300),
        "p99_ms": rng.uniform(50, 900),
    }


def _json(doc: dict) -> str:
    return json.dumps(doc, default=lambda v: v.isoformat() if isinstance(v, datetime) else str(v))


# --------------------------------------------------------------------- setup
@app.post("/setup")
def setup() -> dict[str, Any]:
    """Create the bench data sets (deterministic, seed 42). Takes about a minute."""
    with _lock:
        t0 = time.perf_counter()
        reset()
        rng = random.Random(SEED)
        db = mongodb.get_db()
        r = redis_store.get_client()

        # E2 / E3: KPI histories
        now = datetime.now(UTC).replace(microsecond=0)
        start = now - timedelta(seconds=30 * N_WINDOWS)
        docs = []
        for i in range(N_SERVICES):
            s = _svc(i)
            series = [_kpi(s, start + timedelta(seconds=30 * w), rng) for w in range(N_WINDOWS)]
            docs.extend(series)
            p = r.pipeline(transaction=False)
            for d in series:  # newest first, like sentinel:kpi:series:*
                p.lpush(f"bench:kpi:series:{s}", _json(d))
            latest = series[-1]
            p.hset(f"bench:kpi:latest:{s}", mapping={k: str(v) for k, v in latest.items()})
            p.execute()
        db.bench_kpis.insert_many(docs)
        db.bench_kpis.create_index([("service", ASCENDING), ("window_start", DESCENDING)])

        # E4: layered call graph, same edges in Neo4j and MongoDB
        edges = []
        for layer in range(GRAPH_LAYERS - 1):
            for j in range(GRAPH_WIDTH):
                caller = f"bench-node-{layer}-{j:02d}"
                for k in rng.sample(range(GRAPH_WIDTH), GRAPH_FANOUT):
                    edges.append({"caller": caller, "callee": f"bench-node-{layer + 1}-{k:02d}"})
        nodes = sorted({e["caller"] for e in edges} | {e["callee"] for e in edges})
        db.bench_nodes.insert_many([{"name": n} for n in nodes])
        db.bench_nodes.create_index("name", unique=True)
        db.bench_edges.insert_many([dict(e) for e in edges])
        db.bench_edges.create_index("callee")
        neo4j_store._run(
            "CREATE INDEX bench_service IF NOT EXISTS FOR (s:BenchService) ON (s.name)"
        )
        neo4j_store._run("UNWIND $n AS name MERGE (:BenchService {name: name})", n=nodes)
        neo4j_store._run(
            """UNWIND $e AS e
               MATCH (a:BenchService {name: e.caller}), (b:BenchService {name: e.callee})
               MERGE (a)-[:BENCH_CALLS]->(b)""",
            e=edges,
        )

        # E5: the same log corpus in Elasticsearch and MongoDB
        logs = []
        for n in range(N_LOGS):
            words = rng.choices(WORDS, k=rng.randint(6, 14))
            if rng.random() < 0.01:
                words.insert(rng.randrange(len(words)), rng.choice(RARE))
            logs.append(
                {
                    "@timestamp": (now - timedelta(seconds=n)).isoformat(),
                    "service": _svc(n % N_SERVICES),
                    "level": rng.choice(["INFO"] * 8 + ["WARN", "ERROR"]),
                    "body": " ".join(words),
                }
            )
        es = elastic.get_client()
        es.indices.create(
            index=ES_LOGS,
            settings={"number_of_shards": 1, "number_of_replicas": 0},
            mappings={
                "properties": {
                    "@timestamp": {"type": "date"},
                    "service": {"type": "keyword"},
                    "level": {"type": "keyword"},
                    "body": {"type": "text"},
                }
            },
        )
        es.indices.create(
            index=ES_WRITES, settings={"number_of_shards": 1, "number_of_replicas": 0}
        )
        from elasticsearch import helpers

        helpers.bulk(es, ({"_index": ES_LOGS, "_source": d} for d in logs), chunk_size=2000)
        es.indices.refresh(index=ES_LOGS)
        db.bench_logs.insert_many([dict(d) for d in logs])
        db.bench_logs.create_index([("body", TEXT)])

        check = {
            "e4_same_result": sorted(e4("neo4j", "bench-node-5-00", 3)["services"])
            == sorted(e4("mongodb", "bench-node-5-00", 3)["services"]),
            "e5_same_count": e5("elasticsearch", "nebula")["total"]
            == e5("mongodb", "nebula")["total"],
        }
        return {
            "kpi_docs": len(docs),
            "graph_nodes": len(nodes),
            "graph_edges": len(edges),
            "logs": len(logs),
            "checks": check,
            "seconds": round(time.perf_counter() - t0, 1),
        }


@app.post("/reset")
def reset() -> dict[str, str]:
    db = mongodb.get_db()
    for c in ("bench_kpis", "bench_nodes", "bench_edges", "bench_logs", "bench_writes"):
        db.drop_collection(c)
    r = redis_store.get_client()
    for pattern in ("bench:*",):
        keys = list(r.scan_iter(pattern, count=1000))
        for i in range(0, len(keys), 500):
            r.delete(*keys[i : i + 500])
    neo4j_store._run("MATCH (n:BenchService) DETACH DELETE n")
    neo4j_store._run("MATCH (n:BenchWrite) DELETE n")
    elastic.get_client().indices.delete(index=f"{ES_LOGS},{ES_WRITES}", ignore_unavailable=True)
    return {"status": "reset"}


@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "time": datetime.now(UTC).isoformat()}


# ---------------------------------------------------------------- experiments
def _bad(db: str) -> HTTPException:
    return HTTPException(404, f"database {db!r} not part of this experiment")


@app.post("/e1/{db}")
def e1(db: str) -> dict[str, Any]:
    """Write one KPI document."""
    doc = _kpi(_svc(random.randrange(N_SERVICES)), datetime.now(UTC), random.Random())
    if db == "mongodb":
        mongodb.get_db().bench_writes.insert_one(doc)
    elif db == "redis":
        key = f"bench:write:{random.randrange(WRITE_KEYS)}"
        redis_store.get_client().hset(key, mapping={k: str(v) for k, v in doc.items()})
    elif db == "neo4j":
        neo4j_store._run(
            "CREATE (w:BenchWrite) SET w = $d",
            d={k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in doc.items()},
        )
    elif db == "elasticsearch":
        elastic.get_client().index(
            index=ES_WRITES,
            id=str(uuid.uuid4()),
            document={
                **doc,
                "window_start": doc["window_start"].isoformat(),
                "window_end": doc["window_end"].isoformat(),
            },
        )
    else:
        raise _bad(db)
    return {"ok": True}


@app.get("/e2/{db}")
def e2(db: str, service: str = Query(...)) -> dict[str, Any]:
    """Current state of one service."""
    if db == "redis":
        doc = redis_store.get_client().hgetall(f"bench:kpi:latest:{service}")
    elif db == "mongodb":
        doc = (
            mongodb.get_db().bench_kpis.find_one(
                {"service": service}, {"_id": 0}, sort=[("window_start", DESCENDING)]
            )
            or {}
        )
    else:
        raise _bad(db)
    return {"found": bool(doc), "p95_ms": doc.get("p95_ms")}


@app.get("/e3/{db}")
def e3(db: str, service: str = Query(...), windows: int = 120) -> dict[str, Any]:
    """Last `windows` KPI windows of one service (detector baseline read)."""
    if db == "redis":
        rows = redis_store.get_client().lrange(f"bench:kpi:series:{service}", 0, windows - 1)
    elif db == "mongodb":
        rows = list(
            mongodb.get_db()
            .bench_kpis.find({"service": service}, {"_id": 0})
            .sort("window_start", DESCENDING)
            .limit(windows)
        )
    else:
        raise _bad(db)
    return {"rows": len(rows)}


@app.get("/e4/{db}")
def e4(db: str, service: str = Query(...), depth: int = 3) -> dict[str, Any]:
    """All upstream services within `depth` hops (impact of a failure)."""
    depth = max(1, min(depth, 6))
    if db == "neo4j":
        rows = neo4j_store._run(
            f"""MATCH (u:BenchService)-[:BENCH_CALLS*1..{depth}]->(:BenchService {{name: $s}})
                RETURN DISTINCT u.name AS name""",
            s=service,
        )
        names = [r["name"] for r in rows]
    elif db == "mongodb":
        res = list(
            mongodb.get_db().bench_nodes.aggregate(
                [
                    {"$match": {"name": service}},
                    {
                        "$graphLookup": {
                            "from": "bench_edges",
                            "startWith": "$name",
                            "connectFromField": "caller",
                            "connectToField": "callee",
                            "as": "up",
                            "maxDepth": depth - 1,
                        }
                    },
                    {"$project": {"_id": 0, "names": {"$setUnion": ["$up.caller", []]}}},
                ]
            )
        )
        names = res[0]["names"] if res else []
    else:
        raise _bad(db)
    return {"count": len(names), "services": names}


@app.get("/e5/{db}")
def e5(db: str, q: str = Query(...), limit: int = 20) -> dict[str, Any]:
    """Full-text search in log bodies (all terms must match)."""
    if db == "elasticsearch":
        res = elastic.get_client().search(
            index=ES_LOGS,
            size=limit,
            track_total_hits=True,
            query={"match": {"body": {"query": q, "operator": "and"}}},
        )
        return {"total": res["hits"]["total"]["value"], "returned": len(res["hits"]["hits"])}
    if db == "mongodb":
        coll = mongodb.get_db().bench_logs
        search = " ".join(f'"{w}"' for w in q.split())  # quoted terms = AND in $text
        total = coll.count_documents({"$text": {"$search": search}})
        rows = list(coll.find({"$text": {"$search": search}}, {"_id": 0}).limit(limit))
        return {"total": total, "returned": len(rows)}
    raise _bad(db)
