from datetime import timedelta

import pytest

from ingestion.metrics_agg import WindowAggregator, percentile_from_buckets
from tests.unit.helpers import BASE, gauge_payload, spanmetrics_payload

BOUNDS = [5.0, 10.0, 25.0, 50.0, 100.0]


def test_percentile_interpolates_inside_bucket():
    # 100 values: 50 in (0,10], 50 in (10,20]
    assert percentile_from_buckets([10, 20], [50, 50, 0], 0.5) == pytest.approx(10.0)
    assert percentile_from_buckets([10, 20], [50, 50, 0], 0.95) == pytest.approx(19.0)


def test_percentile_overflow_bucket_reports_last_bound():
    assert percentile_from_buckets([10, 20], [0, 0, 5], 0.95) == 20.0


def test_percentile_empty_is_none():
    assert percentile_from_buckets([10], [0, 0], 0.5) is None


def test_cumulative_span_metrics_become_window_kpis():
    agg = WindowAggregator(window_s=30, grace_s=10)
    # baseline at t=0 (window 10:00:00), then +100 calls (10 errors) at t=15 and +60 calls at t=45
    agg.add_request(
        spanmetrics_payload("cart", 1, 1000, 50, BOUNDS, [500, 300, 150, 80, 20, 0], 10_000)
    )
    agg.add_request(
        spanmetrics_payload("cart", 15, 1090, 60, BOUNDS, [540, 340, 170, 90, 30, 0], 11_200)
    )
    agg.add_request(
        spanmetrics_payload("cart", 45, 1150, 60, BOUNDS, [570, 370, 180, 90, 30, 0], 11_800)
    )

    # nothing closes before window end + grace
    assert agg.pop_closed(BASE + timedelta(seconds=35)) == ([], [])

    metric_docs, kpis = agg.pop_closed(BASE + timedelta(seconds=41))
    assert len(kpis) == 1
    k = kpis[0]
    assert k["service"] == "cart" and k["basis"] == "requests"
    assert k["window_start"] == BASE
    assert k["calls"] == 100 and k["errors"] == 10
    assert k["error_rate"] == pytest.approx(0.1)
    assert k["request_rate"] == pytest.approx(100 / 30)
    assert k["avg_ms"] == pytest.approx(1200 / 120)  # 120 durations in the histogram delta
    # delta buckets: [40, 40, 20, 10, 10, 0] -> p95 rank 95 lies in (50, 100]
    assert 50 < k["p95_ms"] <= 100
    names = {d["metric"] for d in metric_docs}
    assert {"traces.span.metrics.calls", "traces.span.metrics.duration"} <= names

    _, kpis2 = agg.pop_closed(BASE + timedelta(seconds=71))
    assert kpis2[0]["calls"] == 60 and kpis2[0]["errors"] == 0


def test_counter_reset_uses_new_value():
    agg = WindowAggregator()
    agg.add_request(spanmetrics_payload("cart", 1, 1000, 0, BOUNDS, [1, 0, 0, 0, 0, 0], 1))
    # collector restarted: new start time, counter starts again from 7
    new_start = str(int((BASE.timestamp() + 5) * 1e9))
    agg.add_request(
        spanmetrics_payload("cart", 10, 7, 0, BOUNDS, [7, 0, 0, 0, 0, 0], 7, start=new_start)
    )
    _, kpis = agg.pop_closed(BASE, force=True)
    assert kpis[0]["calls"] == 7
    assert agg.stats["resets"] >= 1


def test_client_only_service_falls_back_to_all_spans():
    agg = WindowAggregator()
    agg.add_request(
        spanmetrics_payload("load-generator", 1, 0, 0, BOUNDS, [0] * 6, 0, kind="SPAN_KIND_CLIENT")
    )
    agg.add_request(
        spanmetrics_payload(
            "load-generator", 10, 30, 0, BOUNDS, [30, 0, 0, 0, 0, 0], 90, kind="SPAN_KIND_CLIENT"
        )
    )
    _, kpis = agg.pop_closed(BASE, force=True)
    assert kpis[0]["basis"] == "all" and kpis[0]["calls"] == 30


def test_gauges_and_late_points():
    agg = WindowAggregator(window_s=30, grace_s=0)
    agg.add_request(gauge_payload("frontend", "process.cpu.utilization", 2, 0.2))
    agg.add_request(gauge_payload("frontend", "process.cpu.utilization", 20, 0.4))
    metric_docs, kpis = agg.pop_closed(BASE + timedelta(seconds=30))
    assert kpis == []
    d = metric_docs[0]
    assert d["kind"] == "gauge" and d["count"] == 2
    assert d["avg"] == pytest.approx(0.3) and d["last"] == 0.4 and d["max"] == 0.4
    # a point for the closed window is dropped and counted
    agg.add_request(gauge_payload("frontend", "process.cpu.utilization", 5, 0.9))
    assert agg.stats["late_points"] == 1
