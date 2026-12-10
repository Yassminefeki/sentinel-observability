# Sentinel

[![ci](https://github.com/Yassminefeki/sentinel-observability/actions/workflows/ci.yml/badge.svg)](https://github.com/Yassminefeki/sentinel-observability/actions/workflows/ci.yml)

**Sentinel watches a running microservice shop, notices when something breaks, explains why
with evidence from four NoSQL databases, and proposes the fix, which an operator approves
in one click.**

An academic NoSQL observability project. The shop is the
[OpenTelemetry Demo](https://github.com/open-telemetry/opentelemetry-demo) (about 15
services). Its metrics, traces and logs flow through Apache Kafka into the database that
fits each access pattern:

| Data | Stored in | Why this database |
|---|---|---|
| Current state and 2 h series of every service | **Redis** | in-memory reads every 15 s by the detector, pub/sub when a window closes |
| KPI history, spans, incidents, experiments, audit trail | **MongoDB** | flexible documents, secondary indexes, TTL expiry |
| Service call graph | **Neo4j** | "who calls whom" and "what breaks if X fails" are path queries |
| Logs | **Elasticsearch** | full-text search and aggregations |

The choice is backed by a comparative benchmark of each store against MongoDB as the
general-purpose alternative ([benchmarks](docs/benchmarks.md),
[ADR 0001](docs/adr/0001-polyglot-persistence.md)).

![Dashboard overview during an injected payment fault](docs/report/screenshots/01-overview-fault.png)

## How it works

```
OpenTelemetry Demo ─▶ Collector ─▶ Kafka ─▶ 3 consumers ─▶ MongoDB · Redis · Neo4j · Elasticsearch
                                                                       │
            Dashboard ◀── Action engine ◀── AI analyzer ◀── Detector ◀─┘
```

1. **Detect** (`detection/`). Every 30 s window of every service is scored against its own
   previous hour: a z-score on error rate, p95 latency and request rate for busy services,
   and two low-volume rules (errors, latency) for services with fewer than 5 calls per
   window. Incidents go to MongoDB, deduplicated for 5 min with Redis `SET NX EX`.
   [Method and limits](docs/report/01-detection.md).
2. **Analyze** (`analysis/`). The analyzer gathers evidence from all four databases (KPI
   history, error and slow spans, error logs, callers and dependencies), scores how much it
   can trust that evidence (0–100), and asks an LLM for a report that separates facts from
   hypotheses. Without an API key or when the LLM is rate-limited, an offline report is
   written instead. [Evidence, prompt, trust score](docs/report/02-ai-analysis.md).
3. **Act** (`analysis/actions.py`). Fixed rules, not the LLM, propose actions: `notify` and
   `annotate` run automatically; the real fix (switching the demo's fault flag off) waits
   for an operator's **Approve**. Every decision is an atomic update, recorded in the audit
   trail. [Life cycle and human in the loop](docs/report/03-action-engine.md).
4. **Show** (`dashboard/`). A Streamlit dashboard meant to be understood without reading
   the code: the live pipeline, each incident told as a story (timeline, evidence badged
   by database, report, decision), service charts with incident periods shaded, and the
   dependency graph with *What if this service fails?*.
   [Pages and roles](docs/report/04-dashboard.md), [screenshots](docs/report/screenshots/).

Measured on one `paymentFailure` run (4 Dec 2026): fault detected after **86 s**, report
21 s later, rollback applied **19 s** after the operator's approval, service back to normal
57 s after that.

## Documentation

| Topic | Document |
|---|---|
| Components, data flow, ports | [architecture](docs/architecture.md) |
| Collections, keys, indexes, graph model | [data model](docs/data-model.md), [telemetry formats](docs/telemetry-formats.md) |
| Setting up the data node | [deployment](docs/deployment.md) |
| Users, permissions, network rules | [security](docs/security.md) |
| Fault injection and detection quality | [experiments](docs/experiments.md), [measurement session](docs/measurement-session.md) |
| Database comparison E1–E6 | [benchmarks](docs/benchmarks.md) |
| Report chapters | [detection](docs/report/01-detection.md), [AI analysis](docs/report/02-ai-analysis.md), [action engine](docs/report/03-action-engine.md), [dashboard](docs/report/04-dashboard.md), [evaluation](docs/report/05-evaluation.md) |
| Running the live demo | [demo script](docs/demo-script.md) |

## Architecture

Two PCs linked by **Tailscale**:

| Node | Machine | Runs |
|------|---------|------|
| Data node | Nour's PC | Kafka, MongoDB, Redis, Neo4j, Elasticsearch, Kibana (on demand), 3 consumers — `docker-compose.data.yml` |
| App node | Yesmine's PC | OpenTelemetry Demo (cloned separately), collector extras, detector, analyzer, dashboard, k6 — `docker-compose.app.yml` |

Both PCs publish their ports only on their Tailscale address; nothing is exposed to the
internet. Details: [architecture](docs/architecture.md), [deployment](docs/deployment.md).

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

Settings worth knowing in `.env` (see `.env.example`): `GROQ_API_KEY` for real AI reports
(offline reports without it), `OPERATOR_PASSWORD` to enable Approve / Reject on the
dashboard (read-only without it), `AUTO_ROLLBACK=false` to keep a human approval for every
fix. The detector needs 10 minutes of traffic per service before it scores anything.

Without the data node: uncomment the standalone URIs in `.env`, then
`docker compose -f docker-compose.app.yml --profile standalone up -d`.

The analyzer mounts the demo's flag folder (`DEMO_FLAGD_DIR`, default
`../opentelemetry-demo/src/flagd`) so an operator-approved action can switch a fault flag off.

## Local development
```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
ruff check . && ruff format --check . && pytest tests/unit
```
Unit tests need no database (MongoDB and Redis are faked). The integration tests in
`tests/integration/` run against the real data node and are skipped unless
`SENTINEL_INTEGRATION=1` is set. CI runs ruff, the unit tests and a compose-file check on
every pull request.

## Repository layout
```
common/            shared config (environment variables only)
config/otel-collector/  collector extras for the OpenTelemetry Demo
ingestion/         Kafka consumers (metrics, traces, logs)
storage/           MongoDB, Redis, Neo4j, Elasticsearch access + schemas/
detection/         detector: z-score and low-volume rules
analysis/          evidence builder, trust score, LLM client, analyzer, action engine
dashboard/         Streamlit app (pages in app.py, plain-language helpers in view.py, story.py, pipeline.py)
experiments/       flagd fault scenarios, detection-quality evaluation
reporting/         evaluation report generator
benchmarks/        benchmark API, k6 scripts, pipeline monitor, report
tests/             unit and integration tests
docs/              architecture, data model, deployment, security, experiments, benchmarks, ADRs, report chapters
infra/             Tailscale access rules, Redis start-up (ACL users)
scripts/           host preparation, health checks, synthetic telemetry
```

## Contributing

The team's working rules, kept for anyone reading the history:

- `main` is protected: changes land only through pull requests (1 approval, code owners, green `ci`).
- Branches: `feat/<area>-<topic>` (e.g. `feat/ingestion-metrics-mongo`); also `fix/`, `docs/`, `chore/`.
- **Squash merge** only; the PR title follows **Conventional Commits** (`feat:`, `fix:`, `docs:`, `chore:`...).
- Daily integration at **5 pm**: merge ready PRs and run both stacks together.
- Tags: `v0.1-core` (end-to-end pipeline working), `v1.0` (final delivery).

## Project status

- Done: full pipeline, detection, AI analysis with offline fallback, operator-approved
  rollback, dashboard, access control, database benchmarks.
- In progress: the joint measurement session that fills the evaluation chapter (recall,
  precision, time to detect). Known limitation, measured and kept on purpose: about 10
  false alarms per hour on a no-fault run, all single-window spikes of low or medium
  confidence, none eligible for an automatic rollback.

## Team
- **Nour**: data engineering (Kafka, consumers, databases, experiments, benchmarks).
- **Yesmine**: detection, AI analysis, action engine, dashboard.
