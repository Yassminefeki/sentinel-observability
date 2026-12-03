# Sentinel

Sentinel is an academic NoSQL observability platform. Telemetry (metrics, traces, logs) from
the OpenTelemetry Demo flows through an OpenTelemetry Collector into Apache Kafka 4 (KRaft,
single broker), where three Python consumers store it in the database best suited to each
access pattern: metrics in MongoDB (history) and Redis (current state), traces in MongoDB and
Neo4j (service dependency graph), logs in Elasticsearch. A z-score detector opens
deduplicated incidents, an analyzer gathers evidence from the four databases and asks an LLM
for a report, an action engine proposes automatic or operator-approved actions, and a
Streamlit dashboard shows everything. k6 drives load tests and a comparative study of the
databases.

## Architecture

Two PCs linked by **Tailscale**:

| Node | Machine | Runs |
|------|---------|------|
| Data node | Nour's PC | Kafka, MongoDB, Redis, Neo4j, Elasticsearch, Kibana (on demand), 3 consumers — `docker-compose.data.yml` |
| App node | Yesmine's PC | OpenTelemetry Demo (cloned separately), collector extras, detector, analyzer, dashboard, k6 — `docker-compose.app.yml` |

Details: [architecture](docs/architecture.md), [data model](docs/data-model.md),
[telemetry formats](docs/telemetry-formats.md), [ADR 0001](docs/adr/0001-polyglot-persistence.md),
[data node deployment](docs/deployment.md), [access control](docs/security.md),
[fault injection and detection quality](docs/experiments.md), [benchmarks E1–E6](docs/benchmarks.md).

## Prerequisites
- Docker Engine with Docker Compose v2
- Tailscale on both PCs (same tailnet)
- Python 3.12 for local development
- App node only: a clone of the [OpenTelemetry Demo](https://github.com/open-telemetry/opentelemetry-demo)

### Pinned versions (validated together on 2026-12-03)

| Component | Version |
|---|---|
| Kafka | `apache/kafka:4.0.0` (KRaft) |
| MongoDB | `mongo:7.0.48` |
| Redis | `redis:7.4.12` |
| Neo4j | `neo4j:5.26.27-community` |
| Elasticsearch / Kibana | `8.15.0` |
| Python image | `python:3.12.16-slim`, packages pinned in `requirements.txt` |
| k6 | `grafana/k6:2.4.0` |
| OpenTelemetry Demo | `main` at commit `f03539f3` (3.1.0-338), collector-contrib `0.166.0` |

Pin the demo the same way on a new machine: `git checkout f03539f3` in the demo clone.

## Quick start

### Data node (Nour)
```bash
sudo ./scripts/host-prep.sh   # once: vm.max_map_count for Elasticsearch, Docker starts after Tailscale
cp .env.example .env          # set NOUR_TS_IP, BIND_IP=<Nour's Tailscale IP>, passwords
docker compose -f docker-compose.data.yml up -d --build
./scripts/check-data-node.sh          # containers, ports, topics, lag, row counts, memory
./scripts/check-data-node.sh peek     # one raw message per topic
docker compose -f docker-compose.data.yml --profile kibana up -d kibana   # optional
```
Health checks order the startup: Kafka healthy → topics created → each consumer starts once
its databases are healthy (1–2 min the first time). Tailscale access rules:
[infra/tailscale/acl.hujson](infra/tailscale/acl.hujson). From the app node,
`./scripts/check-from-app-node.sh` tests every port from the host and from a container.

### App node (Yesmine)
```bash
cp .env.example .env          # set NOUR_TS_IP, YESMINE_TS_IP, BIND_IP=<Yesmine's Tailscale IP>
docker compose -f docker-compose.app.yml up -d
```
Collector (targets collector-contrib 0.166.0, started with `make start-minimal`): copy
`config/otel-collector/otelcol-config-extras.yml` (or the `.noo11y` variant for
`make start-minimal-noo11y`) into the demo as `src/otel-collector/otelcol-config-extras.yml`,
and read the comments at the top of the file before overriding pipelines. Dashboard: `http://<YESMINE_TS_IP>:8501`.

Without the data node: uncomment the standalone URIs in `.env`, then
`docker compose -f docker-compose.app.yml --profile standalone up -d`.

The analyzer mounts the demo's flag folder (`DEMO_FLAGD_DIR`, default
`../opentelemetry-demo/src/flagd`) so an operator-approved action can switch a fault flag off.

## What Sentinel does

1. **Detect** (`detection/`): every 30 s window of every service is scored against the
   previous hour. Busy services use a z-score on `error_rate`, `p95_ms` and `request_rate`;
   services with fewer than 5 calls per window use a low-volume rule (at least 3 errors and
   50 % of the calls failing over the last 5 windows). Incidents go to MongoDB, deduplicated
   for 5 min with Redis `SET NX EX`. `load-generator` and `frontend-web` are not scored.
2. **Analyze** (`analysis/`): evidence from the four databases (KPI history, error and slow
   spans, error logs, callers and dependencies) becomes a bounded prompt; the LLM (Groq by
   default, offline fallback without a key) writes the report.
3. **Act**: `notify` and `annotate` run automatically; operator actions wait for
   **Approve** on the dashboard. `disable_feature_flags` is proposed when a demo fault flag
   related to the service is on, and switches it off once approved; restart/scale are manual.
4. **Show** (`dashboard/`): overview, per-service charts, dependency graph, incidents with
   reports and action buttons.

## Experiments and benchmarks

- Fault scenarios and their evaluation (recall, precision, time to detect): see
  [docs/experiments.md](docs/experiments.md).
- Comparative study of the databases (E1-E6) and the pipeline load test: see
  [docs/benchmarks.md](docs/benchmarks.md); results in `benchmarks/results/`.

### Local development
```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
ruff check . && pytest tests/unit
```

## Repository layout
```
common/            shared config (environment variables only)
config/otel-collector/  collector extras for the OpenTelemetry Demo
ingestion/         Kafka consumers (metrics, traces, logs)
storage/           MongoDB, Redis, Neo4j, Elasticsearch access + schemas/
detection/         z-score detector and statistical methods
analysis/          evidence builder, LLM client, incident analyzer, action engine
dashboard/         Streamlit app
experiments/       flagd fault scenarios, detection-quality evaluation
benchmarks/        benchmark API, k6 scripts, pipeline monitor, report
tests/             unit and integration tests
docs/              architecture, data model, deployment, security, experiments, benchmarks, ADRs
infra/             Tailscale access rules, Redis start-up (ACL users)
scripts/           host preparation, health checks, synthetic telemetry
```

## Branching rules
- `main` is protected: changes land only through pull requests (1 approval, code owners, green `ci`).
- Branches: `feat/<area>-<topic>` (e.g. `feat/ingestion-metrics-mongo`); also `fix/`, `docs/`, `chore/`.
- **Squash merge** only; the PR title follows **Conventional Commits** (`feat:`, `fix:`, `docs:`, `chore:`...).
- Daily integration at **5 pm**: merge ready PRs and run both stacks together.
- Tags: `v0.1-core` (end-to-end pipeline working), `v1.0` (final delivery).

## Team
- **Nour**: data engineering (Kafka, consumers, databases, experiments).
- **Yesmine**: detection, AI analysis, dashboard.
