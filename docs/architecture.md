# Architecture

```
 Yesmine's PC (app node)                         Nour's PC (data node)
 ┌──────────────────────────────┐   Tailscale   ┌───────────────────────────────────────────┐
 │ OpenTelemetry Demo + flagd    │               │ Kafka 4 (KRaft, 1 broker)                 │
 │  └ otel-collector ─kafka/sentinel────────────▶│  otel.metrics │ otel.traces │ otel.logs   │
 │                               │    :9092      │       │              │             │       │
 │ detector  ◀── Redis KPI series ───────────────┤ metrics-cons.   traces-cons.   logs-cons.   │
 │ analyzer  ──▶ LLM (Groq / offline fallback)   │  │      │        │      │         │        │
 │ dashboard (Streamlit :8501)   │ Mongo/Redis/  │ MongoDB Redis   MongoDB Neo4j  Elasticsearch│
 │ k6 ──────────────────────────────▶ :8090     │ bench-api (profile bench)                 │
 │ experiments.scenarios (flagd) │  Neo4j/ES     │ db-users (one-shot, access control)       │
 └──────────────────────────────┘               └───────────────────────────────────────────┘
```

## Data flow

1. The demo's collector exports OTLP/JSON to Kafka through one exporter, `kafka/sentinel`,
   with one topic per signal. Its span-metrics connector emits RED metrics every 15 s.
2. Three consumers on the data node store each signal, committing Kafka offsets after
   each write:
   - **metrics** → 30 s windows. Per service: request rate, error rate and p50/p95/p99
     latency (`service_kpis`), plus every other metric per window (`metric_windows`), in
     MongoDB; the latest window and a 2 h series per service in Redis, with a pub/sub
     message per closed window.
   - **traces** → every span in MongoDB (6 h TTL); the service call graph and the
     databases / brokers each service uses in Neo4j (flushed every 10 s).
   - **logs** → Elasticsearch, daily indices, 3-day retention.
3. The **detector** scores each new KPI window against the service's own baseline
   (z-score with warm-up and noise floors; two low-volume rules for services with fewer
   than 5 calls per window) and opens incidents in MongoDB, deduplicated with Redis
   `SET NX EX`.
4. The **analyzer** claims an incident and gathers evidence from the four databases: KPI
   history, error and slow spans, error logs, and neighbours and upstream impact from Neo4j.
   It scores how far that evidence can be trusted (`analysis/trust.py`, 0–100), asks an
   LLM for a report (offline fallback without one) and proposes actions from fixed rules:
   `notify` and `annotate` run at once, the flag rollback waits for an operator.
   `analysis/graph_tools.py` adds what-if impact, silent-service detection and root-cause
   ranking on the graph.
5. The **dashboard** shows the live pipeline, services, the graph and each incident as a
   story, and records operator decisions; every incident change is written to the
   `audit` collection.
6. Once an action is approved, the **analyzer** claims it atomically and executes it
   (switches the demo's fault flag off in the flagd file); the decision and each step are
   audited.

Data contract: [data-model.md](data-model.md). Message formats: [telemetry-formats.md](telemetry-formats.md).

## Why each database

| Access pattern | Store | Why |
|---|---|---|
| Latest state and 2 h series per service, read every 15 s by the detector | Redis | in-memory hash and list reads; pub/sub when a window closes |
| KPI history, spans, incidents, experiments, audit | MongoDB | flexible documents, secondary indexes, TTL expiry |
| Service call graph, upstream impact, root-cause traversal | Neo4j | variable-length path queries |
| Log search and aggregations | Elasticsearch | full-text search, terms aggregations |

The comparative study (E1–E5, [benchmarks.md](benchmarks.md)) measures each choice
against MongoDB as the general-purpose alternative.

## Deployment

- `docker-compose.data.yml` (project `sentinel-data`) on the data node, see
  [deployment.md](deployment.md); `docker-compose.app.yml` (project `sentinel-app`) on the
  app node.
- Ports are published only on each machine's Tailscale IP, and the Tailscale access rules
  allow only the ports Sentinel uses ([infra/tailscale/acl.hujson](../infra/tailscale/acl.hujson)).
- Access control (least-privilege users, Elasticsearch security, audit):
  [security.md](security.md).
- Fault injection and detection quality: [experiments.md](experiments.md).
