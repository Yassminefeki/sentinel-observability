# Architecture

```
 Yesmine's PC (app node)                         Nour's PC (data node)
 ┌──────────────────────────────┐   Tailscale   ┌──────────────────────────────────────┐
 │ OpenTelemetry Demo           │               │ Kafka 4 (KRaft, 1 broker)            │
 │  └ otel-collector ──kafka/*──┼──────────────▶│  otel.metrics / otel.traces / otel.logs
 │                              │   :9092       │        │            │          │      │
 │ detector  ◀──────────────────┼───────────────┤  metrics-cons  traces-cons  logs-cons │
 │ analyzer  ──▶ LLM provider   │  Mongo/Redis/ │    │     │        │    │         │     │
 │ dashboard (Streamlit :8501)  │  Neo4j/ES     │ MongoDB Redis  MongoDB Neo4j  Elastic │
 │ k6                           │               │ Kibana (profile "kibana")            │
 └──────────────────────────────┘               └──────────────────────────────────────┘
```

## Flow
1. The demo's collector exports OTLP/JSON to Kafka (one topic per signal).
2. Consumers on the data node store each signal:
   - metrics → MongoDB (history, time series) + Redis (current state per service)
   - traces → MongoDB (spans) + Neo4j (service dependency graph)
   - logs → Elasticsearch
3. The detector computes z-scores on recent metrics and opens incidents in MongoDB,
   deduplicated with Redis `SET NX EX`.
4. The analyzer builds evidence from the four databases, asks an LLM (provider abstraction,
   offline fallback) for a report and proposes actions (automatic or operator-approved).
5. The Streamlit dashboard shows services, the dependency graph and incidents.

## Deployment
- `docker-compose.data.yml` (project `sentinel-data`) on the data node.
- `docker-compose.app.yml` (project `sentinel-app`) on the app node; profile `standalone`
  runs small local databases, profile `bench` runs k6.
- Ports are published only on `${BIND_IP}` (the machine's Tailscale IP).
