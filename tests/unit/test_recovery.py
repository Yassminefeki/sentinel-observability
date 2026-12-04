import json
from datetime import UTC, datetime

import pytest

from benchmarks import recovery_test as rt

GROUPS = list(rt.TOPICS)
CONSUMERS = list(rt.GROUPS)


def sample(t, lag=10, hb_age=5.0, hb_time=None, phase="x"):
    if hb_time is None and hb_age is not None:
        hb_time = t - hb_age
    hb = dict.fromkeys(CONSUMERS, hb_time)
    return rt.Sample(t, phase, dict.fromkeys(GROUPS, lag), hb)


def test_group_lag_skips_uncommitted_partitions():
    assert rt.group_lag({0: 100, 1: 50, 2: 10}, {0: 90, 1: None, 2: -1001}) == 10
    assert rt.group_lag({0: 100}, {0: 120}) == 0  # never negative


def test_lag_limits_from_baseline():
    limits = rt.lag_limits([{g: 10 for g in GROUPS}, {g: 200 for g in GROUPS}])
    assert limits["sentinel-metrics"] == 300  # 1.5 x max
    small = rt.lag_limits([{g: 4 for g in GROUPS}])
    assert small["sentinel-logs"] == 54  # max + slack
    assert rt.lag_limits([{g: None for g in GROUPS}])["sentinel-traces"] == rt.LAG_SLACK


def test_recovered_needs_heartbeat_after_restore_and_normal_lag():
    limits = dict.fromkeys(GROUPS, 60)
    assert rt.is_recovered(sample(1000, lag=10, hb_age=2), limits, since=990)
    # heartbeat fresh but written before the restore (old process)
    assert not rt.is_recovered(sample(1000, lag=10, hb_age=20), limits, since=990)
    assert not rt.is_recovered(sample(1000, lag=500, hb_age=2), limits, since=990)
    assert not rt.is_recovered(sample(1000, lag=None, hb_age=2), limits, since=990)
    assert not rt.is_recovered(sample(1000, hb_age=None), limits, since=990)


def test_heartbeat_gaps():
    samples = [
        sample(0, hb_age=5),
        sample(5, hb_age=None),
        sample(10, hb_age=None),
        sample(20, hb_age=3),
        sample(25, hb_age=95),  # stale until the end
        sample(40, hb_age=100),
    ]
    assert rt.heartbeat_gaps(samples) == dict.fromkeys(CONSUMERS, 15.0)


def test_window_gaps_counts_missing_empty_and_low():
    t0 = 1_800_000_000 // 30 * 30
    rows = [(t0 + i * 30, 100) for i in range(4)]  # baseline: 4 windows of 100 calls
    rows += [(t0 + 4 * 30, 0), (t0 + 6 * 30, 30), (t0 + 7 * 30, 90)]  # 5 missing
    naive = [(datetime.fromtimestamp(t, UTC).replace(tzinfo=None), c) for t, c in rows]
    gaps = rt.window_gaps(naive, baseline=(t0, t0 + 120), outage=(t0 + 120, t0 + 240))
    assert gaps["expected"] == 4
    assert (gaps["missing"], gaps["empty"], gaps["low"]) == (1, 1, 1)
    assert gaps["baseline_calls_per_window"] == 100
    assert gaps["missing_at"] == [rt._iso(t0 + 150)]


def test_stats_delta_handles_restart():
    before = {"metrics-consumer": {"started": 1, "messages": 100, "late_points": 2}}
    same = {"metrics-consumer": {"started": 1, "messages": 160, "late_points": 7}}
    assert rt.stats_delta(before, same)["metrics-consumer"] == {
        "restarted": False,
        "messages": 60,
        "late_points": 5,
    }
    new = {"metrics-consumer": {"started": 2, "messages": 30, "late_points": 0}}
    assert rt.stats_delta(before, new)["metrics-consumer"]["messages"] == 30


def test_fault_commands():
    start, restore = rt.fault_commands("kafka-stop", "metrics-consumer")
    assert start[-2:] == ["stop", "kafka"] and restore[-2:] == ["start", "kafka"]
    assert rt.fault_commands("consumer-restart", "logs-consumer") == (
        rt.COMPOSE + ["restart", "logs-consumer"],
        None,
    )
    assert rt.fault_commands("offline", "x")[1] == ["sudo", "tailscale", "up"]
    with pytest.raises(ValueError):
        rt.fault_commands("reboot", "x")


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(seconds, 0.001)


class FakeProbe:
    """Lag 10 normally; 500 from the fault until `lag_back_s` after the restore."""

    def __init__(self, clock, lag_back_s=40.0, never_back=False, interrupt_in=None):
        self.clock, self.lag_back_s, self.never_back = clock, lag_back_s, never_back
        self.interrupt_in = interrupt_in
        self.fault_t = self.restore_t = None
        self.executed = []

    def execute(self, cmd):
        self.executed.append(cmd)
        if self.fault_t is None:
            self.fault_t = self.clock()
        else:
            self.restore_t = self.clock()
        return 0

    def sample(self, phase):
        if phase == self.interrupt_in:
            raise KeyboardInterrupt
        t = self.clock()
        bad = self.fault_t is not None and (
            self.never_back or self.restore_t is None or t < self.restore_t + self.lag_back_s
        )
        hb = None if bad else t - 1
        return rt.Sample(
            t,
            phase,
            dict.fromkeys(GROUPS, 500 if bad else 10),
            dict.fromkeys(CONSUMERS, hb),
        )

    def stats(self):
        return {"metrics-consumer": {"started": 1, "messages": 10, "late_points": 0}}

    def kpi_windows(self, start, end):
        rows = []
        for s in range(int(start) // 30 * 30, int(end), 30):
            in_fault = self.fault_t and self.fault_t <= s < self.fault_t + 60
            if not in_fault:
                rows.append((s, 100))
        return rows


def run(probe, clock, tmp_path, **kw):
    return rt.run_test(
        "kafka-stop",
        probe=probe,
        execute=probe.execute,
        clock=clock,
        sleep=clock.sleep,
        baseline_s=60,
        hold_s=60,
        interval_s=5,
        settle_s=300,
        after_s=30,
        out_dir=tmp_path,
        **kw,
    )


def test_run_measures_recovery_and_writes_results(tmp_path):
    clock = Clock()
    probe = FakeProbe(clock)
    s = run(probe, clock, tmp_path)
    assert [c[-1] for c in probe.executed] == ["kafka", "kafka"]  # stop, then start
    assert s["outage_s"] == 60.0
    assert 40 <= s["time_to_recover_s"] <= 45
    assert s["peak_lag"]["sentinel-metrics"] == 500
    assert s["windows"]["missing"] == 2
    assert s["heartbeat_gap_s"]["metrics-consumer"] >= 100
    line = json.loads((tmp_path / "recovery.jsonl").read_text().splitlines()[-1])
    assert line["test"] == "kafka-stop" and (tmp_path / line["csv"]).exists()
    assert "missing 2/" in rt.summary_line(s)


def test_run_reports_no_recovery_within_settle(tmp_path):
    clock = Clock()
    s = run(FakeProbe(clock, never_back=True), clock, tmp_path)
    assert s["time_to_recover_s"] is None
    assert "NOT within 300" in rt.summary_line(s)


def test_interrupt_during_fault_still_restores(tmp_path):
    clock = Clock()
    probe = FakeProbe(clock, interrupt_in="fault")
    with pytest.raises(KeyboardInterrupt):
        run(probe, clock, tmp_path)
    assert [c[-2:] for c in probe.executed] == [["stop", "kafka"], ["start", "kafka"]]


def test_load_env_keeps_environment_first(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nA=from_file\nB='quoted'\nBROKEN\n")
    monkeypatch.setenv("A", "from_env")
    env = rt.load_env(env_file)
    assert env["A"] == "from_env" and env["B"] == "quoted"
