# ADR 0001: Polyglot persistence

- Status: accepted (revised 2026-12-03 after the first run on real demo data)
- Date: 2026-12-03

## Context
Sentinel stores three telemetry signals with very different access patterns: time-ordered
metric history, current per-service state read on every detection cycle, a service call
graph, and free-text logs. The project also aims to compare NoSQL databases.

## Decision
Use one database per access pattern:
- **MongoDB**: per-service KPI windows (`service_kpis`, `metric_windows`, regular
  collections with a unique index and TTL), spans (6 h TTL), incidents, experiments, audit.
- **Redis**: latest KPI window and a 2 h series per service (the detector's input), a
  pub/sub notification per closed window, incident deduplication (`SET NX EX`).
- **Neo4j**: service dependency graph built from parent/child spans, plus the databases
  and brokers each service uses.
- **Elasticsearch**: log search.

Kafka decouples ingestion from storage so each consumer scales and fails independently.

Revision: metrics are pre-aggregated into 30 s windows by the consumer instead of stored as
raw points in a MongoDB time-series collection. Time-series collections do not support
the idempotent upserts the consumer needs (a window may be replayed after a restart), and
the detector reads windows, never raw points.

## Consequences
- More services to operate and secure; memory limits are set on every container.
- No cross-database transactions: consumers are idempotent (unique indexes, upserts).
- Retention differs per store (spans 6 h, KPIs 7 days, logs 3 days, Kafka 6 h) and is
  sized for a 20 GB laptop: about 4.5 MB of spans per minute with the demo.
- Enables the comparative study (k6 benchmarks E1–E6) required by the course.
