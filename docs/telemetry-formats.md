# Telemetry formats

| Topic          | Producer                    | Payload                                   |
|----------------|-----------------------------|-------------------------------------------|
| `otel.metrics` | collector `kafka/metrics`   | OTLP/JSON `ExportMetricsServiceRequest`   |
| `otel.traces`  | collector `kafka/traces`    | OTLP/JSON `ExportTraceServiceRequest`     |
| `otel.logs`    | collector `kafka/logs`      | OTLP/JSON `ExportLogsServiceRequest`      |

Topics: 3 partitions, replication factor 1, retention 6 h / 1 GB per partition,
auto-creation disabled (created by `kafka-init`).

Encoding is `otlp_json` (camelCase field names, e.g. `resourceSpans`, `scopeSpans`,
`traceId`). The service name is the `service.name` resource attribute.

Consumer groups: `sentinel-metrics`, `sentinel-traces`, `sentinel-logs`.
