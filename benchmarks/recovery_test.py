"""Recovery tests for the data node: how long the pipeline takes to recover from a fault.

Three tests, run on nour-pc during the measurement session:

- ``consumer-restart``: restart one consumer container (default metrics-consumer);
- ``kafka-stop``: stop Kafka for ``--hold`` seconds (default 60), then start it again;
- ``offline``: take nour-pc off the tailnet for ``--hold`` seconds (default 120) with
  ``sudo tailscale down`` / ``sudo tailscale up`` (run ``sudo -v`` just before).

Each run samples, every ``--interval`` seconds, the consumer-group lag of the three consumers
(Kafka) and their heartbeats (Redis): a baseline before the fault, during it, then until the
pipeline has recovered (every consumer wrote a fresh heartbeat after the restore and every lag
is back near its baseline). It then counts the 30 s KPI windows of ``service_kpis`` (MongoDB)
that are missing, empty or much lower than the baseline around the outage, and the change in
the metrics consumer's own counters (late and skipped points).

Output: one CSV of samples and one JSON line appended to benchmarks/results/recovery.jsonl,
plus a one-line summary on screen. Everything is read-only except the fault itself; if the run
is interrupted during the fault, the restore command still runs.

    python benchmarks/recovery_test.py check                # connectivity, no fault
    python benchmarks/recovery_test.py consumer-restart
    python benchmarks/recovery_test.py kafka-stop
    sudo -v && python benchmarks/recovery_test.py offline

Credentials and hosts come from the environment, or from .env at the project root:
DATA_NODE_HOST (default 100.66.211.28), KAFKA_BOOTSTRAP, REDIS_APP_USERNAME /
REDIS_APP_PASSWORD, MONGO_READONLY_USERNAME / MONGO_READONLY_PASSWORD.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shlex
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks" / "results"
COMPOSE = ["docker", "compose", "-f", str(ROOT / "docker-compose.data.yml")]

# consumer container -> Kafka consumer group -> topic
GROUPS = {
    "metrics-consumer": "sentinel-metrics",
    "traces-consumer": "sentinel-traces",
    "logs-consumer": "sentinel-logs",
}
TOPICS = {
    "sentinel-metrics": "otel.metrics",
    "sentinel-traces": "otel.traces",
    "sentinel-logs": "otel.logs",
}
DEFAULT_HOLD_S = {"consumer-restart": 0, "kafka-stop": 60, "offline": 120}

WINDOW_S = 30
FRESH_HEARTBEAT_S = 90.0  # heartbeats arrive up to ~60 s apart; keys expire after 120 s
LAG_SLACK = 50  # messages above the baseline maximum still counted as "back to normal"
LOW_WINDOW_RATIO = 0.5  # a window with less than half the baseline calls is "low"
STAT_KEYS = ("messages", "bad_messages", "late_points", "skipped_points")


@dataclass
class Sample:
    t: float
    phase: str
    lags: dict[str, int | None]  # consumer group -> total lag (messages)
    hb_time: dict[str, float | None]  # consumer -> time of its last heartbeat
    errors: list[str] = field(default_factory=list)

    def hb_age(self, consumer: str) -> float | None:
        written = self.hb_time.get(consumer)
        return None if written is None else max(0.0, self.t - written)


# --------------------------------------------------------------------------- pure logic


def group_lag(high: dict[int, int], committed: dict[int, int | None]) -> int:
    """Total lag of a group: high watermark minus committed offset, over its partitions.

    A partition without a committed offset counts as no lag (the consumer starts at the end).
    """
    lag = 0
    for partition, end in high.items():
        done = committed.get(partition)
        if done is None or done < 0:
            continue
        lag += max(0, end - done)
    return lag


def lag_limits(baseline: list[dict[str, int | None]]) -> dict[str, int]:
    """Per group, the lag under which it counts as recovered."""
    limits = {}
    for group in TOPICS:
        values = [s[group] for s in baseline if s.get(group) is not None]
        top = max(values) if values else 0
        limits[group] = max(int(top * 1.5), top + LAG_SLACK)
    return limits


def is_recovered(
    sample: Sample,
    limits: dict[str, int],
    since: float,
    fresh_s: float = FRESH_HEARTBEAT_S,
) -> bool:
    """Every consumer wrote a heartbeat after `since`, and every lag is under its limit."""
    for consumer in GROUPS:
        written, age = sample.hb_time.get(consumer), sample.hb_age(consumer)
        if written is None or written < since or age is None or age > fresh_s:
            return False
    return all(
        sample.lags.get(group) is not None and sample.lags[group] <= limit
        for group, limit in limits.items()
    )


def heartbeat_gaps(samples: list[Sample], fresh_s: float = FRESH_HEARTBEAT_S) -> dict[str, float]:
    """Per consumer, the longest stretch (s) during which its heartbeat was missing or stale."""
    gaps = {}
    ordered = sorted(samples, key=lambda s: s.t)
    for consumer in GROUPS:
        longest, start = 0.0, None
        for s in ordered:
            age = s.hb_age(consumer)
            bad = age is None or age > fresh_s
            if bad and start is None:
                start = s.t
            elif not bad and start is not None:
                longest, start = max(longest, s.t - start), None
        if start is not None and ordered:
            longest = max(longest, ordered[-1].t - start)
        gaps[consumer] = round(longest, 1)
    return gaps


def peak_lags(samples: list[Sample]) -> dict[str, int | None]:
    peaks: dict[str, int | None] = {}
    for group in TOPICS:
        values = [s.lags[group] for s in samples if s.lags.get(group) is not None]
        peaks[group] = max(values) if values else None
    return peaks


def _epoch(value: datetime | float) -> float:
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()
    return float(value)


def _slots(start: float, end: float) -> list[int]:
    first = int(start // WINDOW_S) * WINDOW_S
    return list(range(first, int(end), WINDOW_S)) if end > first else []


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def window_gaps(
    rows: list[tuple[datetime | float, float]],
    baseline: tuple[float, float],
    outage: tuple[float, float],
) -> dict[str, Any]:
    """Compare the 30 s KPI windows around the outage with the baseline.

    `rows`: (window_start, total calls of all services) per window, from MongoDB.
    """
    calls = {int(_epoch(start)) // WINDOW_S * WINDOW_S: round(c or 0) for start, c in rows}
    base = [calls[s] for s in _slots(*baseline) if s in calls]
    ref = statistics.median(base) if base else None
    slots = _slots(*outage)
    missing = [s for s in slots if s not in calls]
    empty = [s for s in slots if s in calls and calls[s] == 0]
    low = [s for s in slots if ref and 0 < calls.get(s, 0) < LOW_WINDOW_RATIO * ref]
    return {
        "expected": len(slots),
        "missing": len(missing),
        "empty": len(empty),
        "low": len(low),
        "baseline_calls_per_window": ref,
        "missing_at": [_iso(s) for s in missing[:20]],
        "empty_at": [_iso(s) for s in empty[:20]],
        "low_at": [_iso(s) for s in low[:20]],
    }


def stats_delta(before: dict[str, dict], after: dict[str, dict]) -> dict[str, dict]:
    """Change of each consumer's counters; after a restart, the counts since the restart."""
    out = {}
    for consumer, now in after.items():
        old = before.get(consumer) or {}
        restarted = old.get("started") != now.get("started")
        delta: dict[str, Any] = {"restarted": restarted}
        for key in STAT_KEYS:
            if isinstance(now.get(key), int | float):
                base = 0 if restarted else old.get(key, 0)
                delta[key] = now[key] - base
        out[consumer] = delta
    return out


def fault_commands(test: str, consumer: str) -> tuple[list[str], list[str] | None]:
    """(command that causes the fault, command that restores; None when nothing to restore)."""
    if test == "consumer-restart":
        return COMPOSE + ["restart", consumer], None
    if test == "kafka-stop":
        return COMPOSE + ["stop", "kafka"], COMPOSE + ["start", "kafka"]
    if test == "offline":
        return ["sudo", "tailscale", "down"], ["sudo", "tailscale", "up"]
    raise ValueError(f"unknown test {test!r}")


def summary_line(s: dict[str, Any]) -> str:
    w = s.get("windows") or {}
    ttr = s.get("time_to_recover_s")
    peaks = ", ".join(f"{g.removeprefix('sentinel-')} {v}" for g, v in s["peak_lag"].items())
    late = (s.get("consumer_stats") or {}).get("metrics-consumer", {}).get("late_points")
    windows = (
        f"windows missing {w['missing']}/{w['expected']}, empty {w['empty']}, low {w['low']}"
        if "expected" in w
        else f"windows: {w.get('error', 'not measured')}"
    )
    return (
        f"{s['test']}: outage {s['outage_s']} s; "
        f"recovered {'NOT within ' + str(s['settle_s']) + ' s' if ttr is None else f'{ttr} s'}"
        f" after restore; peak lag {peaks}; {windows}; late points +{late}"
    )


# --------------------------------------------------------------------------- measurement


class Probe:
    """Reads lag (Kafka), heartbeats (Redis) and KPI windows (MongoDB). Never writes."""

    def __init__(self, env: dict[str, str]) -> None:
        import pymongo
        import redis

        host = env.get("DATA_NODE_HOST", "100.66.211.28")
        self.bootstrap = env.get("KAFKA_BOOTSTRAP", f"{host}:9092")
        self.redis = redis.Redis(
            host=env.get("REDIS_HOST", host),
            port=int(env.get("REDIS_PORT", "6379")),
            username=env.get("REDIS_APP_USERNAME") or None,
            password=env.get("REDIS_APP_PASSWORD") or None,
            socket_timeout=3,
            socket_connect_timeout=3,
        )
        user, password = (
            env.get("MONGO_READONLY_USERNAME"),
            env.get("MONGO_READONLY_PASSWORD"),
        )
        auth = f"{quote_plus(user)}:{quote_plus(password or '')}@" if user else ""
        uri = env.get("RECOVERY_MONGO_URI") or (
            f"mongodb://{auth}{env.get('MONGO_HOST', host)}:{env.get('MONGO_PORT', '27017')}"
            "/?authSource=admin"
        )
        self.mongo = pymongo.MongoClient(uri, serverSelectionTimeoutMS=3000, tz_aware=True)

    def _lags(self, errors: list[str]) -> dict[str, int | None]:
        from confluent_kafka import Consumer, TopicPartition

        lags: dict[str, int | None] = {}
        for group, topic in TOPICS.items():
            # Same group id but never subscribes or commits: reading the committed offsets
            # does not join the group or disturb the real consumer.
            c = Consumer(
                {
                    "bootstrap.servers": self.bootstrap,
                    "group.id": group,
                    "enable.auto.commit": False,
                    "socket.timeout.ms": 3000,
                    "log_level": 0,
                }
            )
            try:
                parts = c.list_topics(topic, timeout=3).topics[topic].partitions
                tps = [TopicPartition(topic, p) for p in parts]
                committed = {tp.partition: tp.offset for tp in c.committed(tps, timeout=3)}
                high = {
                    tp.partition: c.get_watermark_offsets(tp, timeout=3, cached=False)[1]
                    for tp in tps
                }
                lags[group] = group_lag(high, committed)
            except Exception as exc:
                lags[group] = None
                errors.append(f"kafka {group}: {type(exc).__name__}")
            finally:
                c.close()
        return lags

    def stats(self, errors: list[str] | None = None) -> dict[str, dict]:
        out = {}
        for consumer in GROUPS:
            try:
                raw = self.redis.get(f"sentinel:heartbeat:{consumer}")
                if raw:
                    out[consumer] = json.loads(raw)
            except Exception as exc:
                if errors is not None:
                    errors.append(f"redis {consumer}: {type(exc).__name__}")
        return out

    def sample(self, phase: str) -> Sample:
        errors: list[str] = []
        lags = self._lags(errors)
        stats = self.stats(errors)
        hb = {c: (stats[c].get("time") if c in stats else None) for c in GROUPS}
        return Sample(time.time(), phase, lags, hb, errors)

    def kpi_windows(self, start: float, end: float) -> list[tuple[datetime, float]]:
        pipeline = [
            {
                "$match": {
                    "window_start": {
                        "$gte": datetime.fromtimestamp(start, UTC),
                        "$lt": datetime.fromtimestamp(end, UTC),
                    }
                }
            },
            {"$group": {"_id": "$window_start", "calls": {"$sum": "$calls"}}},
        ]
        rows = self.mongo["sentinel"]["service_kpis"].aggregate(pipeline)
        return [(r["_id"], r["calls"]) for r in rows]


def run_test(
    test: str,
    *,
    probe: Any,
    execute: Callable[[list[str]], int],
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    consumer: str = "metrics-consumer",
    baseline_s: float = 120,
    hold_s: float | None = None,
    interval_s: float = 5,
    settle_s: float = 600,
    after_s: float = 60,
    restore: list[str] | None = None,
    out_dir: Path = RESULTS,
) -> dict[str, Any]:
    """Run one recovery test and return (and store) its summary."""
    hold = DEFAULT_HOLD_S[test] if hold_s is None else hold_s
    fault_cmd, restore_cmd = fault_commands(test, consumer)
    if restore is not None:
        restore_cmd = restore
    samples: list[Sample] = []

    def watch(until: float, phase: str, stop: Callable[[Sample], bool] | None = None):
        while clock() < until:
            s = probe.sample(phase)
            samples.append(s)
            if s.errors:
                print(f"  [{phase}] " + "; ".join(s.errors), file=sys.stderr)
            if stop is not None and stop(s):
                return s
            sleep(max(0.0, min(interval_s, until - clock())))
        return None

    t_begin = clock()
    print(f"baseline {baseline_s:.0f} s ...")
    watch(t_begin + baseline_s, "baseline")
    limits = lag_limits([s.lags for s in samples])
    stats_before = probe.stats()

    t_fault = clock()
    print(f"fault at {_iso(t_fault)}: {shlex.join(fault_cmd)}")
    fault_rc = execute(fault_cmd)
    restored = restore_cmd is None
    restore_rc = None
    try:
        if fault_rc != 0:
            raise RuntimeError(f"fault command failed with exit code {fault_rc}")
        watch(t_fault + hold, "fault")
    finally:
        if not restored:  # also when interrupted: never leave the fault in place
            print(f"restore at {_iso(clock())}: {shlex.join(restore_cmd)}")
            restore_rc = execute(restore_cmd)
    t_restore = clock()

    print(f"waiting for recovery (at most {settle_s:.0f} s) ...")
    first_check = t_restore + 2 * interval_s
    recovered = watch(
        t_restore + settle_s,
        "recovery",
        stop=lambda s: s.t >= first_check and is_recovered(s, limits, since=t_restore),
    )
    t_recovered = recovered.t if recovered else None
    watch(clock() + after_s, "after")  # let the last windows reach MongoDB
    t_end = clock()

    stats_after = probe.stats()
    try:
        rows = probe.kpi_windows(t_begin, t_end)
        windows = window_gaps(
            rows,
            baseline=(t_begin, t_fault - WINDOW_S),
            outage=(t_fault - WINDOW_S, (t_recovered or t_end) + WINDOW_S),
        )
    except Exception as exc:
        windows = {"error": f"MongoDB not readable: {type(exc).__name__}"}

    after_fault = [s for s in samples if s.phase != "baseline"]
    summary = {
        "test": test,
        "consumer": consumer if test == "consumer-restart" else None,
        "started_at": _iso(t_begin),
        "fault_at": _iso(t_fault),
        "restored_at": _iso(t_restore),
        "recovered_at": _iso(t_recovered) if t_recovered else None,
        "outage_s": round(t_restore - t_fault, 1),
        "time_to_recover_s": round(t_recovered - t_restore, 1) if t_recovered else None,
        "settle_s": settle_s,
        "interval_s": interval_s,
        "fault_rc": fault_rc,
        "restore_rc": restore_rc,
        "baseline_lag_limit": limits,
        "peak_lag": peak_lags(after_fault),
        "heartbeat_gap_s": heartbeat_gaps(samples),
        "windows": windows,
        "consumer_stats": stats_delta(stats_before, stats_after),
        "samples": len(samples),
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(t_begin, UTC).strftime("%Y%m%dT%H%M%SZ")
    csv_path = out_dir / f"recovery-{test}-{stamp}.csv"
    with csv_path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            ["time", "elapsed_s", "phase"]
            + [f"lag_{g}" for g in TOPICS]
            + [f"hb_age_{c}" for c in GROUPS]
            + ["errors"]
        )
        for s in samples:
            w.writerow(
                [_iso(s.t), round(s.t - t_begin, 1), s.phase]
                + [s.lags.get(g) for g in TOPICS]
                + [None if s.hb_age(c) is None else round(s.hb_age(c), 1) for c in GROUPS]
                + ["; ".join(s.errors)]
            )
    summary["csv"] = csv_path.name
    with (out_dir / "recovery.jsonl").open("a") as f:
        f.write(json.dumps(summary) + "\n")
    return summary


# --------------------------------------------------------------------------- command line


def load_env(path: Path = ROOT / ".env") -> dict[str, str]:
    """os.environ, completed with KEY=VALUE lines of .env (the environment wins)."""
    env = dict(os.environ)
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env.setdefault(key.strip(), value.strip().strip("'\""))
    return env


def _execute(cmd: list[str]) -> int:
    return subprocess.run(cmd, check=False).returncode


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("test", choices=["check", *DEFAULT_HOLD_S])
    p.add_argument("--consumer", choices=list(GROUPS), default="metrics-consumer")
    p.add_argument("--baseline", type=float, default=120, help="seconds before the fault")
    p.add_argument("--hold", type=float, help="seconds the fault lasts (default per test)")
    p.add_argument("--interval", type=float, default=5)
    p.add_argument("--settle", type=float, default=600, help="max seconds to wait for recovery")
    p.add_argument("--after", type=float, default=60, help="seconds sampled after recovery")
    p.add_argument("--restore", help="replace the restore command (quoted, e.g. for tailscale)")
    p.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    args = p.parse_args(argv)

    probe = Probe(load_env())
    if args.test == "check":
        s = probe.sample("check")
        print("lag:", s.lags)
        print(
            "heartbeat age (s):",
            {c: s.hb_age(c) and round(s.hb_age(c), 1) for c in GROUPS},
        )
        now = time.time()
        rows = probe.kpi_windows(now - 300, now)
        print(f"KPI windows in the last 5 min: {len(rows)}")
        print("errors:", s.errors or "none")
        return 0 if not s.errors and rows else 1

    fault_cmd, restore_cmd = fault_commands(args.test, args.consumer)
    if args.restore:
        restore_cmd = shlex.split(args.restore)
    hold = DEFAULT_HOLD_S[args.test] if args.hold is None else args.hold
    if (
        args.test == "offline"
        and subprocess.run(["sudo", "-n", "true"], check=False).returncode != 0
    ):
        print("run `sudo -v` first, so the restore can run without a password prompt")
        return 2
    print(f"test {args.test}: fault `{shlex.join(fault_cmd)}` for {hold:.0f} s", end="")
    print(f", then `{shlex.join(restore_cmd)}`" if restore_cmd else "")
    if not args.yes and input("type yes to start: ").strip().lower() != "yes":
        return 1
    summary = run_test(
        args.test,
        probe=probe,
        execute=_execute,
        consumer=args.consumer,
        baseline_s=args.baseline,
        hold_s=hold,
        interval_s=args.interval,
        settle_s=args.settle,
        after_s=args.after,
        restore=restore_cmd,
    )
    print(summary_line(summary))
    print(f"details: benchmarks/results/{summary['csv']} and benchmarks/results/recovery.jsonl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
