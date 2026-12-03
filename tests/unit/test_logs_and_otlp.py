from ingestion.logs import iter_log_docs, level_from_severity
from ingestion.otlp import any_value, decode, jsonable, span_kind, status_code
from tests.unit.helpers import attr, ns, resource


def test_any_value_types():
    assert any_value({"intValue": "42"}) == 42
    assert any_value({"arrayValue": {"values": [{"stringValue": "a"}, {"boolValue": True}]}}) == [
        "a",
        True,
    ]
    assert any_value({"kvlistValue": {"values": [attr("k", 1.5)]}}) == {"k": 1.5}
    assert any_value(None) is None


def test_enums_and_decode():
    assert span_kind(2) == "SERVER" and span_kind("SPAN_KIND_CLIENT") == "CLIENT"
    assert status_code(2) == "ERROR"
    assert decode(b"not json") is None and decode(b"[1]") is None
    assert decode(b'{"resourceLogs": []}') == {"resourceLogs": []}


def test_jsonable_escapes_dollar_keys_and_huge_ints():
    assert jsonable({"$where": 1, "a.b": 2**70}) == {"_$where": 1, "a.b": str(2**70)}


def test_levels():
    assert level_from_severity(9, "Information") == "INFO"
    assert level_from_severity(17, None) == "ERROR"
    assert level_from_severity(0, "warning") == "WARN"
    assert level_from_severity(0, None) == "UNSPECIFIED"


def test_log_docs():
    payload = {
        "resourceLogs": [
            {
                "resource": resource("payment"),
                "scopeLogs": [
                    {
                        "scope": {"name": "pino"},
                        "logRecords": [
                            {
                                "timeUnixNano": "0",
                                "observedTimeUnixNano": ns(0),
                                "severityNumber": 17,
                                "severityText": "error",
                                "body": {"stringValue": "Payment request failed. Invalid token."},
                                "attributes": [
                                    attr("app.loyalty.level", "gold"),
                                    {
                                        "key": "nested",
                                        "value": {"kvlistValue": {"values": [attr("x", 1)]}},
                                    },
                                ],
                                "traceId": "4bf92f3577b34da6a3ce929d0e0e4736",
                                "spanId": "00f067aa0ba902b7",
                            },
                            {
                                "timeUnixNano": ns(1),
                                "body": {"kvlistValue": {"values": [attr("msg", "hi")]}},
                            },
                        ],
                    }
                ],
            }
        ]
    }
    docs = list(iter_log_docs(payload))
    assert len(docs) == 2
    d = docs[0]
    assert d["_index"] == "sentinel-logs-2026.12.03"
    assert d["service"] == "payment" and d["level"] == "ERROR"
    assert d["@timestamp"].startswith("2026-12-03T10:00:00")
    assert d["attributes"]["nested"] == '{"x": 1}'
    assert d["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert docs[1]["body"] == '{"msg": "hi"}' and docs[1]["trace_id"] is None
