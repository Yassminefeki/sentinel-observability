"""Fault-injection scenarios driven by the OpenTelemetry Demo's feature flags (flagd).

Each run switches one flag in the demo's `src/flagd/demo.flagd.json` (flagd watches the
file and applies the change within seconds), keeps it on for `duration_s`, then restores
the original variant. The run is stored in MongoDB `experiments` (target service, expected
metric, start, end): the ground truth that experiments/evaluation.py compares incidents to.

Run it where the demo runs (Yesmine's PC), with the app image and the flagd folder mounted:

  docker compose -f docker-compose.app.yml run --rm --no-deps \\
    -v "$DEMO_DIR/src/flagd:/flagd" detector \\
    python -m experiments.scenarios run payment-failure

  ... python -m experiments.scenarios list
  ... python -m experiments.scenarios suite --gap 600     # every scenario, 10 min apart
  ... python -m experiments.scenarios restore              # every flag back to off

Ctrl-C (or docker stop) always restores the flag before exiting.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_FLAGD_FILE = "/flagd/demo.flagd.json"


@dataclass(frozen=True)
class Scenario:
    name: str
    flag: str
    variant: str
    culprit: str  # service where the fault is injected (expected root cause)
    expected_services: tuple[str, ...]  # services on which an incident counts as a detection
    keywords: tuple[str, ...]  # words an accurate root-cause analysis should mention
    description: str
    flag: str  # flagd flag key ("" for the baseline run)
    variant: str  # variant switched on during the run
    target_service: str  # service whose KPIs should move first
    expected_metrics: tuple[str, ...]  # KPI(s) the detector should flag
    duration_s: int = 300
    also_affected: tuple[str, ...] = field(default_factory=tuple)  # upstream victims


# Flag keys and variants from the demo's src/flagd/demo.flagd.json.
SCENARIOS: list[Scenario] = [
    Scenario(
        "baseline", "Normal traffic, no fault (false-positive reference)", "", "", "-", (), 600
    ),
    Scenario(
        "payment-failure",
        "payment fails 50 % of charge requests",
        "paymentFailure",
        "50%",
        "payment",
        ("error_rate",),
        also_affected=("checkout", "frontend"),
    ),
    Scenario(
        "payment-unreachable",
        "payment service unavailable",
        "paymentUnreachable",
        "on",
        "checkout",
        ("error_rate",),
        also_affected=("frontend",),
    ),
    Scenario(
        "cart-failure",
        "cart fails 50 % of the time",
        "cartFailure",
        "50%",
        "cart",
        ("error_rate",),
        also_affected=("frontend", "checkout"),
    ),
    Scenario(
        "ad-failure",
        "ad service fails",
        "adFailure",
        "on",
        "ad",
        ("error_rate",),
        also_affected=("frontend",),
    ),
    Scenario(
        "ad-high-cpu",
        "high CPU load in the ad service",
        "adHighCpu",
        "on",
        "ad",
        ("p95_ms",),
        also_affected=("frontend",),
    ),
    Scenario(
        "product-catalog-lock",
        "lock contention on the product catalog database",
        "productCatalogLockContention",
        "on",
        "product-catalog",
        ("p95_ms",),
        also_affected=("frontend", "recommendation", "checkout"),
    ),
    Scenario(
        "recommendation-cache",
        "recommendation cache failure",
        "recommendationCacheFailure",
        "on",
        "recommendation",
        ("p95_ms",),
        also_affected=("frontend",),
    ),
    Scenario(
        "shipping-slowdown",
        "international shipping responses delayed",
        "intlShippingSlowdown",
        "5sec",
        "shipping",
        ("p95_ms",),
        also_affected=("checkout", "frontend"),
    ),
    Scenario(
        "kafka-queue",
        "Kafka queue overload and consumer delay",
        "kafkaQueueProblems",
        "on",
        "accounting",
        ("p95_ms",),
        also_affected=("fraud-detection", "checkout"),
    ),
    Scenario(
        "homepage-flood",
        "load generator floods the home page",
        "loadGeneratorFloodHomepage",
        "on",
        "frontend",
        ("request_rate",),
        also_affected=("frontend-proxy", "product-catalog"),
    ),
]


def get(name: str) -> Scenario:
    for s in SCENARIOS:
        if s.name == name:
            return s
    raise KeyError(f"unknown scenario {name!r}; see `list`")


# ------------------------------------------------------------------- flagd file
class FlagFile:
    """Read/modify the flagd JSON in place (same inode, so flagd's file watcher sees it)."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, data: dict) -> None:
        with open(self.path, "r+", encoding="utf-8") as f:
            f.seek(0)
            f.write(json.dumps(data, indent=2) + "\n")
            f.truncate()

    def get_variant(self, flag: str) -> str:
        return self.load()["flags"][flag]["defaultVariant"]

    def set_variant(self, flag: str, variant: str) -> str:
        """Set the flag's default variant; return the previous one."""
        data = self.load()
        spec = data["flags"].get(flag)
        if spec is None:
            raise KeyError(f"flag {flag!r} not in {self.path}")
        if variant not in spec.get("variants", {}):
            raise KeyError(f"variant {variant!r} not in {sorted(spec['variants'])} for {flag}")
        previous = spec["defaultVariant"]
        spec["defaultVariant"] = variant
        self.save(data)
        return previous

    def reset_all(self, variant: str = "off") -> list[str]:
        """Put every flag that has an `off` variant back to it; return the flags changed."""
        data = self.load()
        changed = []
        for key, spec in data["flags"].items():
            if variant in spec.get("variants", {}) and spec.get("defaultVariant") != variant:
                spec["defaultVariant"] = variant
                changed.append(key)
        if changed:
            self.save(data)
        return changed


# ------------------------------------------------------------------- runner
def _now() -> datetime:
    return datetime.now(UTC)


def _store() -> Any:
    try:
        from storage import mongodb

        mongodb.get_db().command("ping")
        return mongodb
    except Exception as exc:  # the run is still useful without the record, but say so
        print(f"WARNING: MongoDB unavailable, the run is not recorded: {exc}", file=sys.stderr)
        return None


def _raise_interrupt(*_args: Any) -> None:
    raise KeyboardInterrupt


def run(
    scenario: Scenario,
    flags: FlagFile | None,
    duration_s: int | None = None,
    variant: str | None = None,
    dry_run: bool = False,
    store: Any = "auto",
) -> dict:
    """Run one scenario; return the experiment document."""
    duration = duration_s or scenario.duration_s
    variant = variant or scenario.variant
    doc: dict[str, Any] = {
        "scenario": scenario.name,
        "description": scenario.description,
        "flag": scenario.flag or None,
        "variant": variant or None,
        "target_service": scenario.target_service,
        "expected_metrics": list(scenario.expected_metrics),
        "also_affected": list(scenario.also_affected),
        "duration_s": duration,
        "status": "running",
    }
    print(f"{scenario.name}: {scenario.description} ({duration} s)")
    if dry_run:
        print(json.dumps(doc, indent=2))
        return doc
    if scenario.flag and flags is None:
        raise SystemExit("--flagd-file is required for a fault scenario")

    store = _store() if store == "auto" else store
    previous: str | None = None
    old_handler = signal.signal(signal.SIGTERM, _raise_interrupt)
    doc["start"] = _now()
    exp_id = store.insert_experiment(dict(doc)) if store else None
    status = "failed"
    try:
        if scenario.flag:
            previous = flags.set_variant(scenario.flag, variant)
            print(f"{scenario.flag}: {previous} -> {variant} at {doc['start']:%H:%M:%S} UTC")
        _countdown(duration)
        status = "done"
    except KeyboardInterrupt:
        status = "interrupted"
    finally:
        if scenario.flag and previous is not None:
            flags.set_variant(scenario.flag, previous)
            print(f"restored {scenario.flag} -> {previous}")
        doc["end"] = _now()
        doc["status"] = status
        signal.signal(signal.SIGTERM, old_handler)
        if store and exp_id:
            store.update_experiment(exp_id, {"end": doc["end"], "status": status})
    print(f"{scenario.name} {status}: {doc['start']:%H:%M:%S} -> {doc['end']:%H:%M:%S} UTC")
    if status == "interrupted":
        raise KeyboardInterrupt
    return doc


def _countdown(seconds: float) -> None:
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        print(f"  {int(left):>4} s left ", end="\r", flush=True)
        time.sleep(min(10.0, left))
    print()


def suite(flags: FlagFile, gap_s: int, names: list[str] | None, duration_s: int | None) -> None:
    chosen = [get(n) for n in names] if names else [s for s in SCENARIOS if s.flag]
    for i, s in enumerate(chosen):
        run(s, flags, duration_s)
        if i < len(chosen) - 1:
            print(f"cool-down {gap_s} s (lets the baseline recover)")
            _countdown(gap_s)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show the scenarios")
    r = sub.add_parser("run", help="run one scenario")
    r.add_argument("name")
    s = sub.add_parser("suite", help="run several scenarios with a cool-down between them")
    s.add_argument("names", nargs="*", help="default: every fault scenario")
    s.add_argument("--gap", type=int, default=600, help="seconds between scenarios (default 600)")
    rs = sub.add_parser("restore", help="set every flag back to off")
    for p in (r, s, rs):
        p.add_argument("--flagd-file", default=DEFAULT_FLAGD_FILE)
    for p in (r, s):
        p.add_argument("--duration", type=int, help="override the scenario duration (s)")
    r.add_argument("--variant", help="override the variant (e.g. 100%%)")
    r.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    try:
        if a.cmd == "list":
            for sc in SCENARIOS:
                flag = f"{sc.flag}={sc.variant}" if sc.flag else "-"
                print(
                    f"{sc.name:<22} {flag:<36} {sc.target_service:<16} "
                    f"{','.join(sc.expected_metrics) or '-':<14} {sc.duration_s} s"
                )
        elif a.cmd == "run":
            sc = get(a.name)
            flags = FlagFile(a.flagd_file) if sc.flag and not a.dry_run else None
            run(sc, flags, a.duration, a.variant, a.dry_run)
        elif a.cmd == "suite":
            suite(FlagFile(a.flagd_file), a.gap, a.names, a.duration)
        elif a.cmd == "restore":
            print("reset to off:", FlagFile(a.flagd_file).reset_all() or "nothing to change")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
