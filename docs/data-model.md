# Data model

> Draft. Any change here is a data-contract change: update this file in the same PR.

## MongoDB (`sentinel` database)
| Collection  | Content                         | Key fields / indexes                       |
|-------------|---------------------------------|--------------------------------------------|
| `metrics`   | metric data points (time series)| timeField `ts`, metaField `{service, name}`|
| `spans`     | flattened spans                 | `traceId`, `(service, startTimeUnixNano)`  |
| `incidents` | incidents, reports, actions     | `(status, created_at)`; schema in `storage/schemas/incident.schema.json` |

## Redis
| Key                           | Type   | Content                         | TTL      |
|-------------------------------|--------|---------------------------------|----------|
| `current:<service>`           | hash   | latest value per metric         | TODO     |
| `incident:dedup:<svc>:<metric>` | string | dedup lock (`SET NX EX`)      | 300 s    |

## Neo4j
- `(:Service {name})`
- `(:Service)-[:CALLS {count, last_seen}]->(:Service)`

## Elasticsearch
- Index `sentinel-logs-YYYY.MM.DD`: flattened OTLP log records (service, severity, body,
  traceId, spanId, timestamp). Mapping TODO.
