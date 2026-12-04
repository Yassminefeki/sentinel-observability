# Data model (data contract)

What the ingestion consumers write, and what the app services (detector, analyzer,
dashboard) can read. Changing a field here is a contract change: update this file in
the same pull request and tell the other person.

Read helpers exist for everything below: `storage/mongodb.py`, `storage/redis_store.py`,
`storage/neo4j_store.py`, `storage/elastic.py`. Prefer them to raw queries.

## Kafka topics

| Topic | Producer | Payload | Consumer group |
|---|---|---|---|
| `otel.metrics` | collector `kafka/sentinel` | OTLP/JSON `ExportMetricsServiceRequest` | `sentinel-metrics` |
| `otel.traces` | collector `kafka/sentinel` | OTLP/JSON `ExportTraceServiceRequest` | `sentinel-traces` |
| `otel.logs` | collector `kafka/sentinel` | OTLP/JSON `ExportLogsServiceRequest` | `sentinel-logs` |

3 partitions each, retention 6 h or 1 GB per partition, 2 MiB max message.
In OTLP/JSON, 64-bit integers (timestamps, counts) are strings and IDs are hex.
Real samples: [telemetry-formats.md](telemetry-formats.md) (D1).

## MongoDB, database `sentinel`

All times are UTC `Date`s.

### `service_kpis`: one document per service per 30 s window (main detector input)

Derived from the span_metrics connector (`traces.span.metrics.calls` and
`traces.span.metrics.duration`).

| Field | Type | Meaning |
|---|---|---|
| `service` | string | `service.name` |
| `window_start`, `window_end` | Date | `[start, end)`, aligned on multiples of 30 s |
| `window_s` | int | 30 |
| `basis` | string | `requests` = SERVER + CONSUMER spans; `all` = every span kind (only for services that serve no requests, e.g. load-generator) |
| `calls` | number | spans in the window |
| `errors` | number | spans with status ERROR |
| `request_rate` | number | calls per second |
| `error_rate` | number | errors / calls (0 when calls = 0) |
| `avg_ms`, `p50_ms`, `p95_ms`, `p99_ms` | number or null | latency in ms; percentiles are interpolated from histogram buckets |

Unique on `(service, window_start)`. Expires after `METRICS_RETENTION_DAYS` (7).
**No document = no traffic in that window**: the detector treats a short gap as 0 calls.
A gap of more than 15 minutes is treated as an outage (missing data), not as zero
traffic (#27). A window is written about 20 s after it ends (`METRICS_GRACE_S`).

### `metric_windows`: every metric, per service, per 30 s window

| Field | Type | Meaning |
|---|---|---|
| `service`, `metric`, `unit` | string | |
| `kind` | string | `gauge`, `counter` (monotonic sum, as delta) or `histogram` |
| `window_start`, `window_end` | Date | |
| `count`, `sum`, `avg`, `min`, `max` | number | over the points (gauge/counter) or observations (histogram) of the window; `min`/`max` are null for cumulative histograms |
| `last` | number | gauges only |
| `rate_per_s` | number | counters only: `sum / 30` |
| `p50`, `p95`, `p99` | number | histograms only, in the metric's unit |

Attributes are aggregated away (one series per service and metric name).
Unique on `(service, metric, window_start)`. Expires after 7 days.

### `incidents`: written by the detector, updated by the analyzer

Shape: `storage/schemas/incident.schema.json` (`created_at` / `updated_at` stored as UTC Dates).
Helpers: `insert_incident`, `list_incidents(limit, status, service)`, `get_incident`,
`claim_open_incident` (atomically `open` → `analyzing`, oldest first; also reclaims an
incident left in `analyzing` for 5 minutes by a crashed analyzer), `update_incident(id,
fields, actor="system")` (every update is written to `audit`).
Functions return the Mongo `_id` as a string field `id`. No TTL.

Fields added by the analyzer since v0.9-rc (`analysis/trust.py`, `analysis/incident_analyzer.py`).
Incidents analyzed before that have none of them, so readers must treat them as optional:

| Field | Type | Meaning |
|---|---|---|
| `trust` | object | observability trust score of the evidence: `score` (0–100), `level` (`high` ≥ 75, `medium` ≥ 50, else `low`), `components` (`freshness`, `observations`, `signals`, `graph`, 0–25 each), `notes` (list of strings) |
| `detection_confidence` | string | `high` / `medium` / `low`, graded from the detection itself (z-score ≥ 6 high, ≥ 4 medium; low-volume error rule high at ≥ 80 % errors) |
| `offline_report` | bool | `true` when `report` is the offline fallback (no LLM configured, rate limit, timeout); its text then starts with `[offline fallback report` |

Automatic actions (`mode: automatic`: `notify`, `annotate`, and `disable_feature_flags` only
when `AUTO_ROLLBACK=true`, both trust level and detection confidence are high, and at least
10 calls are behind the anomaly, `AUTO_ROLLBACK_MIN_CALLS`, #24) never pass
through `approved`: the analyzer runs them while it holds the claimed incident and stores them
directly as `done` / `failed` in the same `update_incident`, audited as `incident.update`.

Each element of `actions` (analysis/actions.py) has an `id` (12 hex characters, assigned by
`insert_incident` / `update_incident` when missing; older incidents are back-filled when a
consumer starts) and a `status` that only moves along this life cycle, one atomic update
per step (storage/mongodb.py):

| Step | Function | Caller | Extra fields set |
|---|---|---|---|
| `proposed` → `approved` / `rejected` | `decide_action(incident_id, action_id, decision, actor)` | dashboard | `decided_by`, `decided_at` |
| `approved` → `executing` | `claim_approved_action(actor, incident_id=None)` → `(incident, action)` or `None` | analyzer | `claimed_at` |
| `executing` → `done` / `manual` / `failed` | `finish_action(incident_id, action_id, status, result)` | analyzer | `result`, `finished_at` |

Each returns `True` (or the claimed action) only if that call made the change, so two
operators, or two analyzer cycles, can never act on the same action twice. Every step
writes an `action.transition` entry to `audit`. Writing the whole `actions` list with
`update_incident` remains possible (e.g. when the analyzer first stores the proposals), but
must not be used to change one action.

### `experiments`: one document per fault-injection run (experiments/scenarios.py)

| Field | Type | Meaning |
|---|---|---|
| `scenario`, `description` | string | e.g. `payment-failure` |
| `flag`, `variant` | string or null | flagd flag switched on (null for `baseline`) |
| `target_service` | string | service whose KPIs should move first |
| `expected_metrics` | list | KPIs the detector should flag (`error_rate`, `p95_ms`, `request_rate`) |
| `also_affected` | list | upstream services that may fail too (count as detections) |
| `start`, `end`, `duration_s` | Date, Date, int | fault window |
| `status` | string | `running`, `done`, `interrupted`, `failed` |

Read by experiments/evaluation.py (precision, recall, time to detect). No TTL.

### `audit`: append-only trail of changes

`{time, actor, action, target, details}`; written by `update_incident` (action
`incident.update`, details = new status / actions and the changed field names) and by
`audit_event()`. Expires after `AUDIT_RETENTION_DAYS` (30).

### `spans`: one document per span

| Field | Type |
|---|---|
| `trace_id`, `span_id`, `parent_span_id` (null for roots) | hex string |
| `service`, `name`, `scope` | string |
| `kind` | `SERVER`, `CLIENT`, `PRODUCER`, `CONSUMER`, `INTERNAL`, `UNSPECIFIED` |
| `start`, `end` | Date |
| `duration_ms` | number |
| `status_code` | `UNSET`, `OK`, `ERROR` |
| `status_message` | string or null |
| `attributes`, `resource` | object (OTel keys kept, e.g. `attributes["http.route"]`) |
| `events` | list of `{name, time, attributes}` (first 20) |
| `http_method`, `http_status`, `http_route`, `rpc_service`, `rpc_method`, `db_system`, `messaging_system`, `peer_service` | copied from attributes when present |

Unique on `(trace_id, span_id)`. Expires after `SPAN_TTL_HOURS` (6: the demo produces about
2,700 spans / 4.5 MB per minute, so 6 h is about 1 million spans).

## Redis

| Key | Type | Content |
|---|---|---|
| `sentinel:services` | set | every service seen |
| `sentinel:kpi:latest:<service>` | hash | last `service_kpis` document (strings; null = "") |
| `sentinel:kpi:series:<service>` | list | last 240 KPI windows (2 h) as JSON, newest first |
| `sentinel:heartbeat:<consumer>` | string | JSON stats of `metrics-consumer`, `traces-consumer`, `logs-consumer`; expires after 120 s, so a missing key means that consumer is down |
| channel `sentinel:kpi` | pub/sub | one JSON KPI document each time a window closes |

| `incident:dedup:<service>:<metric>` | string | detector dedup lock (`SET NX EX`, 300 s), see `try_acquire_incident_lock` |
| `sentinel:notifications` | list + pub/sub channel | last 200 `notify` actions as JSON (`time`, `incident_id`, `service`, `metric`, `value`, `text`); TTL 24 h, refreshed on each push |

The detector can `SUBSCRIBE sentinel:kpi` to react as soon as a window closes, and read
`get_kpi_series()` for the baseline (no MongoDB query needed for the last 2 h).
Redis runs with `maxmemory 256mb` and `noeviction`: every key the app writes needs a TTL.

## Neo4j

```
(:Service {name, first_seen, last_seen})
(:Dependency {key: "database:redis", name, type})       type: database | messaging
(:Service)-[:CALLS {calls, errors, duration_ms_sum, first_seen, last_seen, last_error}]->(:Service)
(:Service)-[:USES  {same properties}]->(:Dependency)
```

An edge `A -[:CALLS]-> B` means a span of B had a parent span in A. Counters are
cumulative since the edge was created; `last_seen` / `last_error` tell whether it is active.
Written every 10 s. Read helpers: `get_dependency_graph` (active edges), `get_service_graph`, `get_upstream` (who is affected when a
service fails), `get_downstream` (what a service depends on), `get_neighbours`, `get_dependencies`.

## Elasticsearch

Daily indices `sentinel-logs-YYYY.MM.DD` (template `sentinel-logs`, 1 shard, 0 replicas,
deleted after `LOG_RETENTION_DAYS` = 3). Mapping is strict:

| Field | Type |
|---|---|
| `@timestamp` | date |
| `service`, `level` (`TRACE` … `FATAL`, `UNSPECIFIED`), `severity_text`, `trace_id`, `span_id`, `scope` | keyword |
| `severity_number` | byte |
| `body` | text, plus `body.raw` keyword (first 512 chars) for aggregations |
| `attributes`, `resource` | flattened (query as `attributes.app.user.id`) |

Read helpers: `search_logs(service, since_ms, limit, ...)` (errors first), `error_counts_by_service`,
`top_error_messages`.
