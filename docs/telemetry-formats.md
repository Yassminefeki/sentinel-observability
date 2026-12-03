# Telemetry formats

| Topic          | Producer                    | Payload                                   |
|----------------|-----------------------------|-------------------------------------------|
| `otel.metrics` | collector `kafka/sentinel`  | OTLP/JSON `ExportMetricsServiceRequest`   |
| `otel.traces`  | collector `kafka/sentinel`  | OTLP/JSON `ExportTraceServiceRequest`     |
| `otel.logs`    | collector `kafka/sentinel`  | OTLP/JSON `ExportLogsServiceRequest`      |

One exporter, `kafka/sentinel`, with a topic per signal (config/otel-collector/).
Topics: 3 partitions, replication factor 1, retention 6 h / 1 GB per partition, 2 MiB max message,
auto-creation disabled (created by `kafka-init`).

Encoding is `otlp_json` (camelCase field names, e.g. `resourceSpans`, `scopeSpans`,
`traceId`). 64-bit integers (timestamps, counts, `asInt`) are JSON strings;
`traceId` / `spanId` are hex; span `kind` and `status.code` are integers. The service name is the `service.name` resource attribute.

Consumer groups: `sentinel-metrics`, `sentinel-traces`, `sentinel-logs`.

What the consumers write from these messages: [data-model.md](data-model.md).

## Real samples

TODO (D1): one trimmed message per topic, recorded with `./scripts/check-data-node.sh peek`.
