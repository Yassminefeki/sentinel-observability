# ADR 0001: Polyglot persistence

- Status: accepted
- Date: 2026-12-03

## Context
Sentinel stores three telemetry signals with very different access patterns: time-ordered
metric history, current per-service state read on every detection cycle, a service call
graph, and free-text logs. The project also aims to compare NoSQL databases.

## Decision
Use one database per access pattern:
- **MongoDB**: metric history (time-series collections), spans, incidents.
- **Redis**: current state and incident deduplication (`SET NX EX`).
- **Neo4j**: service dependency graph built from traces.
- **Elasticsearch**: log search.

Kafka decouples ingestion from storage so each consumer scales and fails independently.

## Consequences
- More services to operate and secure; memory limits are set on every container.
- No cross-database transactions: consumers must be idempotent where possible.
- Enables the comparative study (k6 benchmarks) required by the course.
