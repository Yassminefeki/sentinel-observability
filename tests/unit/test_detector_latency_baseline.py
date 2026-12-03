from datetime import timedelta

from detection import baseline as bl
from detection import detector
from detection.detector import LowVolumeLatencyRule, evaluate
from tests.unit.test_detector import T0, FakeRedis, baseline_series, kpi

RULE = LowVolumeLatencyRule()  # defaults: x3, +200 ms, 2 of the last 4 windows


def quiet(n=40, calls=(2, 0, 3, 1, 2), p95=(90, 110, 100, 95, 105)):
    """Low-traffic service (shipping-like): 0-3 calls per window, p95 around 100 ms."""
    return [kpi(i, calls=calls[i % 5], p95=p95[i % 5] if calls[i % 5] else None)
            for i in range(n)]


def slow(i, calls=2, p95=5100.0):
    return kpi(i, calls=calls, p95=p95)


# ------------------------------------------------------- low-volume latency rule
def test_slow_low_traffic_service_is_detected_after_two_windows():
    series = quiet() + [slow(40), slow(41)]
    hits = evaluate("shipping", series, low_volume_latency=RULE)
    assert [(a.metric, a.method) for a in hits] == [("p95_ms", "low_volume_latency")]
    a = hits[0]
    assert a.value == 5100 and 90 <= a.mean <= 110  # baseline = median p95 (~100 ms)
    assert a.kpi["confirmed_windows"] == 2 and a.to_incident()["detection_method"] == \
        "low_volume_latency"


def test_one_slow_window_is_not_enough():
    assert evaluate("shipping", quiet() + [slow(40)], low_volume_latency=RULE) == []


def test_idle_window_between_slow_windows_still_confirms():
    series = quiet() + [slow(40), kpi(41, calls=0), slow(42)]
    assert [a.method for a in evaluate("shipping", series, low_volume_latency=RULE)] == [
        "low_volume_latency"]


def test_factor_and_minimum_delta_are_both_required():
    # 2.5x the median: under the factor
    assert evaluate("shipping", quiet() + [slow(40, p95=250), slow(41, p95=250)],
                    low_volume_latency=RULE) == []
    # 3.5x a 20 ms median but only +50 ms: under the minimum delta
    fast = quiet(p95=(20, 20, 20, 20, 20))
    assert evaluate("shipping", fast + [slow(40, p95=70), slow(41, p95=70)],
                    low_volume_latency=RULE) == []


def test_warm_up_needs_enough_baseline_windows():
    assert evaluate("shipping", quiet(12) + [slow(12), slow(13)], low_volume_latency=RULE) == []


def test_busy_service_keeps_using_the_zscore_rule():
    series = baseline_series() + [kpi(40, calls=60, p95=500), kpi(41, calls=60, p95=500)]
    assert [a.method for a in evaluate("cart", series, low_volume_latency=RULE)] == ["zscore"]


def test_thresholds_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("DETECTOR_LATENCY_FACTOR", "10")
    monkeypatch.setenv("DETECTOR_LATENCY_MIN_DELTA_MS", "50")
    monkeypatch.setenv("DETECTOR_LATENCY_CONFIRM", "3")
    rule = LowVolumeLatencyRule.from_env()
    assert (rule.factor, rule.min_delta_ms, rule.confirm) == (10, 50, 3)
    # 51x the median, but only 2 slow windows where 3 are required
    assert evaluate("shipping", quiet() + [slow(40), slow(41)], low_volume_latency=rule) == []


# -------------------------------------------------------------- baseline exclusions
def at(i):
    return T0 + timedelta(seconds=30 * i)


def test_experiment_and_incident_intervals():
    exps = [{"flag": "paymentFailure", "start": at(10), "end": at(15)},
            {"flag": "adFailure", "start": at(20), "duration_s": 60},
            {"flag": "", "start": at(30), "end": at(35)}]  # baseline run: ignored
    assert bl.experiment_intervals(exps, grace=timedelta(0)) == [(at(10), at(15)),
                                                                 (at(20), at(22))]
    incs = [{"service": "cart", "created_at": at(12), "window_start": at(11)},
            {"service": "ad", "created_at": at(12)}]
    assert bl.incident_intervals("cart", incs, before=timedelta(0),
                                 after=timedelta(seconds=60)) == [(at(11), at(14))]


def test_windows_overlapping_an_interval_leave_the_baseline():
    windows = [kpi(i) for i in range(6)]
    kept = bl.clean_history(windows, [(at(2), at(4))])
    assert [w["window_start"] for w in kept] == [kpi(i)["window_start"] for i in (0, 1, 4, 5)]


def contaminated():
    """A busy service whose baseline contains an earlier fault (windows 10-14 at 50 %)."""
    return [kpi(i, calls=60, error_rate=0.5 if 10 <= i < 15 else 0.0) for i in range(40)]


def test_previous_fault_hides_a_new_one_until_it_is_excluded():
    series = contaminated() + [kpi(40, calls=60, error_rate=0.3)]
    assert evaluate("cart", series) == []  # baseline inflated by the old fault
    hits = evaluate("cart", series, excluded=[(at(10), at(15))])
    assert [a.metric for a in hits] == ["error_rate"] and hits[0].mean == 0.0


def test_the_window_being_scored_is_never_excluded():
    series = baseline_series() + [kpi(40, calls=60, error_rate=0.4)]
    ongoing = [(at(39), at(60))]  # an experiment running right now
    assert [a.metric for a in evaluate("cart", series, excluded=ongoing)] == ["error_rate"]


class FakeMongoWithHistory:
    def __init__(self, experiments=(), incidents=()):
        self.experiments, self.incidents = list(experiments), list(incidents)
        self.inserted, self.reads = [], 0

    def list_experiments(self, since, until):
        self.reads += 1
        return self.experiments

    def incidents_between(self, since, until):
        return self.incidents

    def insert_incident(self, doc):
        self.inserted.append(doc)
        return str(len(self.inserted))


def test_detector_applies_exclusions_and_refreshes_them_once_a_minute(monkeypatch):
    series = contaminated() + [kpi(40, calls=60, error_rate=0.3)]
    mongo = FakeMongoWithHistory(experiments=[{"flag": "paymentFailure", "start": at(10),
                                               "end": at(15)}])
    monkeypatch.setattr(detector, "redis_store", FakeRedis(series))
    monkeypatch.setattr(detector, "mongodb", mongo)
    d = detector.Detector()
    now = at(41) + timedelta(seconds=20)
    assert d.run_once(now) == 1 and mongo.inserted[0]["metric"] == "error_rate"
    d.run_once(now + timedelta(seconds=15))
    assert mongo.reads == 1  # not re-read within a minute
    d.run_once(now + timedelta(seconds=75))
    assert mongo.reads == 2


def test_detector_keeps_working_if_exclusions_cannot_be_read(monkeypatch):
    class Broken(FakeMongoWithHistory):
        def list_experiments(self, since, until):
            raise ConnectionError("mongodb down")

    series = baseline_series() + [kpi(40, error_rate=0.5)]
    mongo = Broken()
    monkeypatch.setattr(detector, "redis_store", FakeRedis(series))
    monkeypatch.setattr(detector, "mongodb", mongo)
    assert detector.Detector().run_once(at(41) + timedelta(seconds=20)) == 1
