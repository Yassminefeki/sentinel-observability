from datetime import UTC, datetime, timedelta

from detection import detector
from detection.detector import evaluate, fill_gaps

T0 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)


def kpi(i, calls=60.0, error_rate=0.0, p95=20.0, rate=None):
    start = T0 + timedelta(seconds=30 * i)
    return {
        "service": "cart",
        "window_start": start.isoformat(),
        "window_end": (start + timedelta(seconds=30)).isoformat(),
        "calls": calls,
        "errors": calls * error_rate,
        "request_rate": calls / 30 if rate is None else rate,
        "error_rate": error_rate,
        "p95_ms": p95,
    }


def baseline_series(n=40):
    # small natural noise on latency and traffic
    return [kpi(i, calls=60 + (i % 3), p95=20 + (i % 4)) for i in range(n)]


def test_fill_gaps_inserts_zero_traffic_windows():
    series = [kpi(0), kpi(3)]
    filled = fill_gaps(series)
    assert len(filled) == 4
    assert filled[1]["calls"] == 0 and filled[1]["request_rate"] == 0.0
    assert filled[1]["p95_ms"] is None


def test_fill_gaps_drops_history_before_a_long_outage():
    # up to MAX_FILL_GAP_WINDOWS missing windows: still quiet traffic, filled with zeros
    short = fill_gaps([kpi(0), kpi(detector.MAX_FILL_GAP_WINDOWS + 1)])
    assert len(short) == detector.MAX_FILL_GAP_WINDOWS + 2
    # one more: an outage, the windows before it are dropped
    long = fill_gaps([kpi(0), kpi(1), kpi(detector.MAX_FILL_GAP_WINDOWS + 3), kpi(40)])
    assert [w["window_start"] for w in long[:1]] == [
        kpi(detector.MAX_FILL_GAP_WINDOWS + 3)["window_start"]
    ]
    assert len(long) == 40 - (detector.MAX_FILL_GAP_WINDOWS + 3) + 1


def test_no_request_rate_alarm_after_an_overnight_gap():
    # 2026-12-04: Redis still held the previous evening's windows when the PCs came back,
    # the 15 h gap became a zero-traffic baseline and every service's normal request rate
    # was flagged (mean 0, z up to 78) for an hour.
    overnight = 15 * 3600 // 30
    yesterday = baseline_series()
    today = [kpi(40 + overnight + i, calls=60 + (i % 3), p95=20 + (i % 4)) for i in range(40)]
    for n in range(1, len(today) + 1):
        assert evaluate("cart", yesterday + today[:n]) == [], n
    # the restarted baseline still detects a real fault once warmed up
    spike = kpi(40 + overnight + 40, calls=60, error_rate=0.4)
    assert [a.metric for a in evaluate("cart", yesterday + today + [spike])] == ["error_rate"]


def test_no_anomaly_on_normal_window():
    series = baseline_series() + [kpi(40, calls=61, p95=21)]
    assert evaluate("cart", series) == []


def test_error_rate_spike_is_detected():
    series = baseline_series() + [kpi(40, calls=60, error_rate=0.4)]
    anomalies = evaluate("cart", series)
    assert [a.metric for a in anomalies] == ["error_rate"]
    incident = anomalies[0].to_incident()
    assert incident["service"] == "cart" and incident["status"] == "open"
    assert incident["value"] == 0.4 and incident["zscore"] >= 3


def test_small_error_rate_on_clean_baseline_is_ignored():
    # z is huge (sigma floor 0.02) but 3 % stays under the 5 % minimum
    series = baseline_series() + [kpi(40, calls=60, error_rate=0.03)]
    assert all(a.metric != "error_rate" for a in evaluate("cart", series))


def test_latency_drop_is_not_an_incident_but_traffic_drop_is():
    series = baseline_series() + [kpi(40, calls=60, p95=1.0)]
    assert evaluate("cart", series) == []
    series = baseline_series() + [kpi(40, calls=3, p95=20)]
    assert [a.metric for a in evaluate("cart", series)] == ["request_rate"]


def test_warm_up_returns_nothing():
    series = baseline_series(10) + [kpi(10, error_rate=0.9)]
    assert evaluate("cart", series) == []


def test_window_with_too_few_calls_is_not_scored_for_errors():
    series = baseline_series() + [kpi(40, calls=2, error_rate=1.0)]
    assert all(a.metric != "error_rate" for a in evaluate("cart", series))


class FakeRedis:
    def __init__(self, series):
        self.series = series
        self.locks = set()

    def list_services(self):
        return ["cart"]

    def get_kpi_series(self, service, n):
        return self.series[-n:]

    def try_acquire_incident_lock(self, key, ttl):
        if key in self.locks:
            return False
        self.locks.add(key)
        return True


class FakeMongo:
    def __init__(self):
        self.inserted = []

    def insert_incident(self, doc):
        self.inserted.append(doc)
        return str(len(self.inserted))


def test_run_once_scores_each_window_once_and_dedups(monkeypatch):
    series = baseline_series() + [kpi(40, error_rate=0.5)]
    fake_redis, fake_mongo = FakeRedis(series), FakeMongo()
    monkeypatch.setattr(detector, "redis_store", fake_redis)
    monkeypatch.setattr(detector, "mongodb", fake_mongo)
    now = T0 + timedelta(seconds=30 * 41 + 20)
    d = detector.Detector()
    assert d.run_once(now) == 1
    assert d.run_once(now) == 0  # same window: not scored again
    fake_redis.series.append(kpi(41, error_rate=0.5))
    d.last_scored.clear()
    assert d.run_once(now + timedelta(seconds=30)) == 0  # dedup lock still held
    assert len(fake_mongo.inserted) == 1


def test_run_once_skips_stale_series(monkeypatch):
    series = baseline_series() + [kpi(40, error_rate=0.5)]
    monkeypatch.setattr(detector, "redis_store", FakeRedis(series))
    monkeypatch.setattr(detector, "mongodb", FakeMongo())
    late = T0 + timedelta(hours=1)
    assert detector.Detector().run_once(late) == 0


# ------------------------------------------------------------- low-volume rule
def low_traffic(n=40, calls=(2, 0, 3, 1, 0)):
    """Payment-like service: 0-3 calls per window, no errors."""
    return [kpi(i, calls=calls[i % len(calls)], p95=50) for i in range(n)]


def failing(i, calls):
    return kpi(i, calls=calls, error_rate=1.0, p95=50)


def test_low_volume_failure_is_detected():
    series = low_traffic() + [failing(40, 2), failing(41, 1), failing(42, 2)]
    anomalies = evaluate("payment", series)
    assert [a.metric for a in anomalies] == ["error_rate"]
    a = anomalies[0]
    # last 5 windows: one healthy call before the failure, then 5 failed calls
    assert a.method == "low_volume" and a.value == 5 / 6 and a.mean == 0.0
    assert a.to_incident()["detection_method"] == "low_volume"
    assert a.kpi == {"errors": 5.0, "calls": 6.0, "windows": 5}


def test_single_low_volume_error_is_ignored():
    series = low_traffic() + [kpi(40, calls=0), failing(41, 1)]
    assert evaluate("payment", series) == []


def test_low_volume_rule_needs_an_error_in_the_newest_window():
    series = low_traffic() + [failing(40, 2), failing(41, 2), kpi(42, calls=2)]
    assert evaluate("payment", series) == []


def test_low_volume_rule_ignores_a_service_that_always_fails_often():
    noisy = [kpi(i, calls=2, error_rate=0.8, p95=50) for i in range(40)]
    series = noisy + [failing(40, 2), failing(41, 2), failing(42, 2)]
    # 100 % now vs 80 % before: under the 0.3 minimum increase
    assert evaluate("payment", series) == []


def test_low_volume_rule_needs_warm_up():
    series = low_traffic(10) + [failing(10, 2), failing(11, 2), failing(12, 2)]
    assert evaluate("payment", series) == []


def test_busy_service_still_uses_the_zscore_rule():
    series = baseline_series() + [kpi(40, calls=60, error_rate=0.4)]
    assert [a.method for a in evaluate("cart", series)] == ["zscore"]


def test_excluded_services_are_not_scored(monkeypatch):
    class Excluded(FakeRedis):
        def list_services(self):
            return ["load-generator", "frontend-web"]

    series = baseline_series() + [kpi(40, error_rate=0.9)]
    fake_mongo = FakeMongo()
    monkeypatch.setattr(detector, "redis_store", Excluded(series))
    monkeypatch.setattr(detector, "mongodb", fake_mongo)
    now = T0 + timedelta(seconds=30 * 41 + 20)
    assert detector.Detector().run_once(now) == 0 and fake_mongo.inserted == []
