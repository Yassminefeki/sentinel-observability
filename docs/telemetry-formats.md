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

Recorded on 2026-12-04 from the live topics (demo running on yesmine-pc) with a read-only
consumer (no committed offsets), then trimmed: a few resource attributes, one metric of each kind,
the first data point, the payment-related spans and the first log records. Entries named `…` mark
what was cut; IP addresses are replaced by `<ip>`. Sizes of the recorded messages: metrics
185 KB, traces 23 KB, logs 3 KB.

Of the last 24 messages on `otel.metrics`, 2 were an empty `{}`: the collector sometimes exports an
empty batch, and consumers must skip such messages.

### `otel.metrics` (resource `payment`)

```json
{
  "resourceMetrics": [
    {
      "resource": {
        "attributes": [
          {"key": "service.namespace", "value": {"stringValue": "opentelemetry-demo"}},
          {"key": "service.version", "value": {"stringValue": "3.1.0"}},
          {"key": "service.name", "value": {"stringValue": "payment"}},
          {"key": "telemetry.sdk.language", "value": {"stringValue": "nodejs"}},
          {"key": "telemetry.sdk.name", "value": {"stringValue": "opentelemetry"}},
          {"key": "telemetry.sdk.version", "value": {"stringValue": "3.1.1"}},
          {"key": "…", "value": {"stringValue": "23 more attributes omitted"}}
        ]
      },
      "scopeMetrics": [
        {
          "scope": {"name": "spanmetricsconnector"},
          "metrics": [
            {
              "name": "traces.span.metrics.calls",
              "sum": {
                "dataPoints": [
                  {
                    "attributes": [
                      {"key": "service.name", "value": {"stringValue": "payment"}},
                      {
                        "key": "span.name",
                        "value": {"stringValue": "oteldemo.PaymentService/Charge"}
                      },
                      {"key": "span.kind", "value": {"stringValue": "SPAN_KIND_SERVER"}},
                      {"key": "status.code", "value": {"stringValue": "STATUS_CODE_UNSET"}},
                      {"key": "…", "value": {"stringValue": "1 more attributes omitted"}}
                    ],
                    "startTimeUnixNano": "1796395399338494452",
                    "timeUnixNano": "1796395998362288133",
                    "asInt": "27"
                  },
                  {"…": "6 more data points"}
                ],
                "aggregationTemporality": 2,
                "isMonotonic": true
              }
            }
          ]
        },
        {
          "scope": {"name": "spanmetricsconnector"},
          "metrics": [
            {
              "name": "traces.span.metrics.duration",
              "unit": "ms",
              "histogram": {
                "dataPoints": [
                  {
                    "attributes": [
                      {"key": "service.name", "value": {"stringValue": "payment"}},
                      {"key": "span.name", "value": {"stringValue": "charge"}},
                      {"key": "span.kind", "value": {"stringValue": "SPAN_KIND_INTERNAL"}},
                      {"key": "status.code", "value": {"stringValue": "STATUS_CODE_UNSET"}},
                      {"key": "…", "value": {"stringValue": "1 more attributes omitted"}}
                    ],
                    "startTimeUnixNano": "1796395399338494452",
                    "timeUnixNano": "1796395998362288133",
                    "count": "27",
                    "sum": 68.65490300000002,
                    "bucketCounts": ["24", "0", "0", "0", "1", "2", "… 11 more"],
                    "explicitBounds": [2, 4, 6, 8, 10, 50, "… 10 more"]
                  },
                  {"…": "6 more data points"}
                ],
                "aggregationTemporality": 2
              }
            }
          ]
        }
      ],
      "…": "2 metrics in this resource; 17 resource(s) in the message"
    }
  ]
}
```

### `otel.traces` (resource `checkout`)

```json
{
  "resourceSpans": [
    {
      "resource": {
        "attributes": [
          {"key": "service.name", "value": {"stringValue": "checkout"}},
          {"key": "service.namespace", "value": {"stringValue": "opentelemetry-demo"}},
          {"key": "service.version", "value": {"stringValue": "3.1.0"}},
          {"key": "telemetry.sdk.language", "value": {"stringValue": "go"}},
          {"key": "telemetry.sdk.name", "value": {"stringValue": "opentelemetry"}},
          {"key": "telemetry.sdk.version", "value": {"stringValue": "1.47.0"}},
          {"key": "…", "value": {"stringValue": "19 more attributes omitted"}}
        ]
      },
      "scopeSpans": [
        {
          "scope": {
            "name": "go.opentelemetry.io/contrib/instrumentation/google.golang.org/grpc/otelgrpc",
            "version": "0.72.0"
          },
          "spans": [
            {
              "traceId": "b5dadfc9d79055602b28e4ded9820bfb",
              "spanId": "d8a88f7f467d6dc4",
              "parentSpanId": "c9dbad0842b3e6dc",
              "flags": 257,
              "name": "oteldemo.PaymentService/Charge",
              "kind": 3,
              "startTimeUnixNano": "1796396433669694652",
              "endTimeUnixNano": "1796396433671747912",
              "attributes": [
                {
                  "key": "rpc.method",
                  "value": {"stringValue": "oteldemo.PaymentService/Charge"}
                },
                {"key": "rpc.system.name", "value": {"stringValue": "grpc"}},
                {"key": "server.address", "value": {"stringValue": "<ip>"}},
                {"key": "server.port", "value": {"intValue": "50051"}},
                {"key": "rpc.response.status_code", "value": {"stringValue": "OK"}}
              ],
              "status": {}
            },
            {
              "traceId": "818cbcd8d6966ccabc803f568a650972",
              "spanId": "c84a1d1c05fc6acb",
              "parentSpanId": "801696bf5d1868a4",
              "flags": 257,
              "name": "oteldemo.PaymentService/Charge",
              "kind": 3,
              "startTimeUnixNano": "1796396436678646299",
              "endTimeUnixNano": "1796396436680335165",
              "attributes": [
                {
                  "key": "rpc.method",
                  "value": {"stringValue": "oteldemo.PaymentService/Charge"}
                },
                {"key": "rpc.system.name", "value": {"stringValue": "grpc"}},
                {"key": "server.address", "value": {"stringValue": "<ip>"}},
                {"key": "server.port", "value": {"intValue": "50051"}},
                {"key": "rpc.response.status_code", "value": {"stringValue": "OK"}}
              ],
              "status": {}
            }
          ]
        }
      ],
      "…": "28 spans in this resource; 1 resource(s) in the message"
    }
  ]
}
```

### `otel.logs` (resource `checkout`)

```json
{
  "resourceLogs": [
    {
      "resource": {
        "attributes": [
          {"key": "service.name", "value": {"stringValue": "checkout"}},
          {"key": "service.namespace", "value": {"stringValue": "opentelemetry-demo"}},
          {"key": "service.version", "value": {"stringValue": "3.1.0"}},
          {"key": "telemetry.sdk.language", "value": {"stringValue": "go"}},
          {"key": "telemetry.sdk.name", "value": {"stringValue": "opentelemetry"}},
          {"key": "telemetry.sdk.version", "value": {"stringValue": "1.47.0"}},
          {"key": "…", "value": {"stringValue": "11 more attributes omitted"}}
        ]
      },
      "scopeLogs": [
        {
          "scope": {"name": "checkout"},
          "logRecords": [
            {
              "timeUnixNano": "1796396433517332499",
              "observedTimeUnixNano": "1796396433518597679",
              "severityNumber": 9,
              "severityText": "INFO",
              "body": {"stringValue": "placing order"},
              "attributes": [
                {
                  "key": "user_id",
                  "value": {"stringValue": "745de210-eff3-11f1-9ff9-ee4cdc596438"}
                },
                {"key": "user_currency", "value": {"stringValue": "USD"}}
              ],
              "flags": 1,
              "traceId": "b5dadfc9d79055602b28e4ded9820bfb",
              "spanId": "c9dbad0842b3e6dc"
            },
            {
              "timeUnixNano": "1796396433671858026",
              "observedTimeUnixNano": "1796396433671865938",
              "severityNumber": 9,
              "severityText": "INFO",
              "body": {
                "stringValue": "Payment charged: transaction e1e11ab6-194b-4031-901f-ed04d4d14ed6 in 2 ms"
              },
              "attributes": [
                {
                  "key": "demo.payment.transaction.id",
                  "value": {"stringValue": "e1e11ab6-194b-4031-901f-ed04d4d14ed6"}
                },
                {"key": "demo.order.amount", "value": {"doubleValue": 717.87}}
              ],
              "flags": 1,
              "traceId": "b5dadfc9d79055602b28e4ded9820bfb",
              "spanId": "c9dbad0842b3e6dc"
            }
          ]
        }
      ],
      "…": "4 records in this resource; 1 resource(s) in the message"
    }
  ]
}
```
