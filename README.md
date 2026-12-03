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

Details: [docs/architecture.md](docs/architecture.md), [docs/data-model.md](docs/data-model.md),
[docs/telemetry-formats.md](docs/telemetry-formats.md), [ADR 0001](docs/adr/0001-polyglot-persistence.md).

## Prerequisites
- Docker Engine with Docker Compose v2
- Tailscale on both PCs (same tailnet)
- Python 3.12 for local development
- App node only: a clone of the [OpenTelemetry Demo](https://github.com/open-telemetry/opentelemetry-demo)

> **TODO:** pin exact image versions (`KAFKA_VERSION`, `ELASTIC_VERSION`, k6) and Python
> package versions before v0.1-core. The values in `.env.example` are placeholders.

## Quick start

### Data node (Nour)
```bash
cp .env.example .env          # set NOUR_TS_IP, BIND_IP=<Nour's Tailscale IP>, passwords, versions
docker compose -f docker-compose.data.yml up -d
docker compose -f docker-compose.data.yml --profile kibana up -d kibana   # optional
```

### App node (Yesmine)
```bash
cp .env.example .env          # set NOUR_TS_IP, YESMINE_TS_IP, BIND_IP=<Yesmine's Tailscale IP>
docker compose -f docker-compose.app.yml up -d
```
Collector (targets collector-contrib 0.166.0, started with `make start-minimal`): copy `config/otel-collector/otelcol-config-extras.yml` into the demo
(`src/otel-collector/otelcol-config-extras.yml`), replace `<NOUR_TS_IP>`, and read the
comments at the top of the file before overriding pipelines. Dashboard: `http://<YESMINE_TS_IP>:8501`.

Without the data node: uncomment the standalone URIs in `.env`, then
`docker compose -f docker-compose.app.yml --profile standalone up -d`.

Benchmarks:
`docker compose -f docker-compose.app.yml --profile bench run --rm k6 run /scripts/smoke.js`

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
experiments/       scenarios and evaluation
benchmarks/        k6 scripts and results
tests/             unit and integration tests
docs/              architecture, data model, telemetry formats, ADRs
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
