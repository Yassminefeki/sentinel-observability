<div align="center">

# Sentinel

**NoSQL observability for microservices: detect an incident, explain it with evidence from four databases, fix it with one approval**

[![CI](https://github.com/Yassminefeki/sentinel-observability/actions/workflows/ci.yml/badge.svg)](https://github.com/Yassminefeki/sentinel-observability/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
![Kafka](https://img.shields.io/badge/Kafka-4.0%20KRaft-231f20)
![MongoDB](https://img.shields.io/badge/MongoDB-7.0-47a248)
![Redis](https://img.shields.io/badge/Redis-7.4-dc382d)
![Neo4j](https://img.shields.io/badge/Neo4j-5.26-4581c3)
![Elasticsearch](https://img.shields.io/badge/Elasticsearch-8.15-005571)
![OpenTelemetry](https://img.shields.io/badge/OpenTelemetry-Demo-f5a800)
![Streamlit](https://img.shields.io/badge/dashboard-Streamlit-ff4b4b)

*Faculté des Sciences de Sfax — Département d'Informatique et des Communications*
*NoSQL · I2 · 2026–2027*

</div>

---

## Overview

Sentinel watches a running microservice shop, the
[OpenTelemetry Demo](https://github.com/open-telemetry/opentelemetry-demo) (about 15
services), notices when something breaks, explains why, and proposes the fix, which an
operator approves in one click. Its metrics, traces and logs flow through Apache Kafka into
the database that fits each access pattern:

| Data | Store | Why this database |
|---|---|---|
| Current state and 2 h series of every service | **Redis** | in-memory reads every 15 s by the detector, pub/sub when a window closes |
| KPI history, spans, incidents, experiments, audit trail | **MongoDB** | flexible documents, secondary indexes, TTL expiry |
| Service call graph | **Neo4j** | "who calls whom" and "what breaks if X fails" are path queries |
| Logs | **Elasticsearch** | full-text search and aggregations |

On top of the storage layer: a statistical **detector**, an **AI analyzer** that gathers
evidence from the four databases and asks an LLM for a report, an **action engine** with a
human in the loop, and a **dashboard** meant to be understood without reading the code.

## Dashboard

![Overview during an injected payment fault](docs/report/screenshots/01-overview-fault.png)

| Incident story, waiting for the operator | After approval and recovery |
|---|---|
| ![Incident story before the decision](docs/report/screenshots/02-incident-waiting-for-operator.png) | ![Incident story after recovery](docs/report/screenshots/03-incident-recovered.png) |
| **Services: incident period shaded** | **Dependency graph: what if payment fails?** |
| ![Services page, payment](docs/report/screenshots/04-services-payment.png) | ![Blast radius of payment](docs/report/screenshots/05-dependency-graph-what-if-payment.png) |

- **Overview**: the live pipeline, stage by stage, with its last sign of life; service
  health; one plain sentence per active incident.
- **Incident story**: summary, timeline with the time between steps, *Why we think so*
  (each piece of evidence badged with the database it came from), the AI report split into
  facts and hypotheses, the trust score, Approve / Reject for operators.
- **Services** and **Dependency graph**: charts with incident periods shaded, the call
  graph coloured by health, and the blast radius of a failure.

The dashboard runs on the team's private network (Tailscale), so there is no public live
demo; the screenshots above come from a real run. Details:
[docs/report/04-dashboard.md](docs/report/04-dashboard.md).

## Key points

- **One database per access pattern.** Each store is used for what it does best, and the
  choice is measured against MongoDB as the general-purpose alternative (benchmarks E1–E6,
  [ADR 0001](docs/adr/0001-polyglot-persistence.md)).
- **Detection that fits the data.** Most demo services get only 1–4 calls per 30 s window,
  too few for a z-score; two low-volume rules (errors, latency) cover them, and a gap of
  more than 15 minutes is treated as an outage, not as zero traffic.
- **The LLM explains, it never acts.** Actions come from fixed rules; the report is
  attached, not parsed, so a hallucination cannot trigger a fix. A trust score (0–100) says
  how complete the evidence was, and an offline report is written when the LLM is
  unavailable.
- **Human in the loop, atomically.** The real fix (switching the fault flag off) waits for an
  operator; every decision is one conditional MongoDB update, so two operators or two
  analyzers can never both win, and every step is written to the audit trail.
- **Two machines, nothing exposed.** Data node and app node talk over Tailscale, ports are
  published only on the Tailscale addresses, and every service uses a least-privilege
  database user ([security](docs/security.md)).

## Results

One full `paymentFailure` run (4 December 2026, flag set to 100 %, dashboard in demo mode):

| Step | Time | Since the previous step |
|---|---|---|
| Fault injected | 16:54:40 UTC | – |
| Anomaly detected on `payment` (low-volume error rule) | 16:56:07 | **86 s** |
| Evidence gathered, AI report, fix proposed | 16:56:28 | 21 s |
| Rollback approved by the operator | 16:58:13 | (operator) |
| Fault flag switched off | 16:58:32 | **19 s** |
| Error rate back to normal | 16:59:30 | 57 s |

**Reading the table.**
- Detection takes about 1.5 minutes because `payment` has 1–4 calls per window: the
  low-volume rule waits for at least 3 errors and 50 % failures over the last 5 windows. A
  busy service is caught in a single 30 s window.
- The AI report of that run is the offline fallback: the free Groq quota was used up
  (HTTP 429). The evidence and the proposed fix do not depend on the LLM, so the story is
  unchanged.

## Architecture

```mermaid
flowchart LR
    subgraph APP["App node (Yesmine's PC)"]
        D[OpenTelemetry Demo<br/>+ flagd] --> C[Collector]
        DET[Detector]
        AN[AI analyzer<br/>+ action engine]
        UI[Dashboard<br/>Streamlit]
    end
    subgraph DATA["Data node (Nour's PC)"]
        K[[Kafka 4<br/>otel.metrics · otel.traces · otel.logs]]
        K --> CM[metrics consumer] & CT[traces consumer] & CL[logs consumer]
        CM --> R[(Redis)] & M[(MongoDB)]
        CT --> M & N[(Neo4j)]
        CL --> E[(Elasticsearch)]
    end
    C -- "Tailscale :9092" --> K
    R --> DET --> M
    M & R & N & E --> AN
    AN -- report, actions --> M
    AN -- "approved: flag off" --> D
    M & R & N & E --> UI
    UI -- "Approve / Reject" --> M
    AN <--> LLM([Groq LLM<br/>or offline fallback])
```

Details: [docs/architecture.md](docs/architecture.md).

## Quick start

Prerequisites: Docker Engine with Compose v2, Tailscale on both PCs (same tailnet), Python
3.12 for local development, and on the app node a clone of the
[OpenTelemetry Demo](https://github.com/open-telemetry/opentelemetry-demo) pinned to
commit `f03539f3`.

### 1. Data node (databases, Kafka, consumers)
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

### 2. App node (demo, detector, analyzer, dashboard)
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

### 3. Inject a fault and watch it

```bash
DEMO_DIR=~/opentelemetry-demo
APP="docker compose -f docker-compose.app.yml run --rm --no-deps -v $DEMO_DIR/src/flagd:/flagd detector"
$APP python -m experiments.scenarios run payment-failure
```

Then follow the incident on the dashboard; the full walkthrough is the
[demo script](docs/demo-script.md).

## Commands

| Command | Purpose |
|---|---|
| `docker compose -f docker-compose.data.yml up -d --build` | Start the data node |
| `docker compose -f docker-compose.app.yml up -d` | Start detector, analyzer and dashboard |
| `./scripts/check-data-node.sh` | Containers, ports, topics, consumer lag, row counts |
| `./scripts/check-data-node.sh peek` | One raw message per Kafka topic |
| `./scripts/check-from-app-node.sh` | Every data-node port, from the host and from a container |
| `python -m experiments.scenarios list` / `run <name>` / `suite` | Fault scenarios (run through `$APP`, see above) |
| `python -m experiments.evaluation` | Score detection against the injected faults |
| `python -m reporting.evaluation_report` | Build the evaluation tables and chart |
| `bash benchmarks/run_benchmarks.sh` | Benchmarks E1–E5 with k6 |
| `ruff check . && ruff format --check .` | Lint and formatting |
| `pytest tests/unit` | Unit tests (no database needed) |
| `SENTINEL_INTEGRATION=1 pytest tests/integration` | Integration tests against the data node |

## Project structure

```
sentinel-observability/
├── .github/             CI workflow, code owners, PR and issue templates
├── analysis/            evidence builder, trust score, LLM client, analyzer, action engine, graph tools
├── benchmarks/          benchmark API, k6 scripts, pipeline monitor, report
├── common/              shared configuration (environment variables only)
├── config/otel-collector/  collector extras for the OpenTelemetry Demo
├── dashboard/           Streamlit app: app.py (pages), view.py, story.py, pipeline.py
├── detection/           detector: z-score and low-volume rules
├── docs/                architecture, data model, deployment, security, report chapters
├── experiments/         flagd fault scenarios, detection-quality evaluation
├── infra/               Tailscale access rules, Redis start-up (ACL users)
├── ingestion/           Kafka consumers: metrics, traces, logs
├── reporting/           evaluation report generator
├── scripts/             host preparation, health checks, credentials, synthetic telemetry
├── storage/             MongoDB, Redis, Neo4j, Elasticsearch access + schemas
├── tests/               unit tests (faked databases) and integration tests
├── docker-compose.data.yml   data node stack
├── docker-compose.app.yml    app node stack
└── Dockerfile           one image for every Python service
```

## Documentation

| Document | Content |
|---|---|
| [Architecture](docs/architecture.md) | Components, data flow, why each database, deployment |
| [Data model](docs/data-model.md) | Collections, keys, indexes, graph model: the data contract |
| [Telemetry formats](docs/telemetry-formats.md) | What the collector writes to Kafka |
| [Deployment](docs/deployment.md) | Setting up the data node step by step |
| [Security](docs/security.md) | Least-privilege users, Elasticsearch security, network rules |
| [Experiments](docs/experiments.md) | Fault scenarios and how detection is scored |
| [Measurement session](docs/measurement-session.md) | Runbook for the joint evaluation |
| [Benchmarks](docs/benchmarks.md) | Database comparison E1–E6 |
| [ADR 0001](docs/adr/0001-polyglot-persistence.md) | Why several databases instead of one |
| [Demo script](docs/demo-script.md) | Five-minute live demo, with fallbacks |
| Report | [Detection](docs/report/01-detection.md) · [AI analysis](docs/report/02-ai-analysis.md) · [Action engine](docs/report/03-action-engine.md) · [Dashboard](docs/report/04-dashboard.md) · [Evaluation](docs/report/05-evaluation.md) |

## Tech stack

| Concern | Tool |
|---|---|
| System under observation | OpenTelemetry Demo, flagd feature flags for fault injection |
| Telemetry collection | OpenTelemetry Collector (contrib 0.166.0), span-metrics connector |
| Transport | Apache Kafka 4 (KRaft, single broker, one topic per signal) |
| Storage | MongoDB, Redis, Neo4j, Elasticsearch (+ Kibana on demand) |
| Detection | z-score and low-volume rules in Python |
| AI analysis | Groq (`openai/gpt-oss-120b`), offline fallback |
| Dashboard | Streamlit, Graphviz |
| Load and benchmarks | k6 |
| Network | Tailscale (two PCs, access rules per port) |
| Quality | pytest, Ruff, GitHub Actions |
| Packaging | Docker, Docker Compose |

## Pinned versions

Validated together on 2026-12-03.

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

## Contributing

`main` is protected: changes land only through pull requests (one approval, code owners,
green CI), squash-merged, with a [Conventional Commits](https://www.conventionalcommits.org)
title. Branches: `feat/<area>-<topic>`, `fix/`, `docs/`, `chore/`.

## Authors

- **Yassmine Feki** — detection, AI analysis, action engine, dashboard — Faculté des Sciences de Sfax
- **Nour Al Houda Ben Slimene** — data engineering: Kafka, consumers, databases, experiments, benchmarks — Faculté des Sciences de Sfax

## License

No license has been chosen yet, so the code is shared for reading only (all rights
reserved). The OpenTelemetry Demo is a separate project under its own Apache 2.0 license.
