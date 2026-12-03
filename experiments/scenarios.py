"""Fault-injection scenarios driven by the OpenTelemetry Demo's feature flags.

Each scenario switches one fault flag on for `fault_s` seconds, then off, then waits
`cooldown_s` seconds (longer than the detector's 300 s dedup lock) before the next one.
The run timeline is stored in MongoDB (`experiment_runs`) for experiments/evaluation.py.

Run on the app node (the analyzer container has the demo flag folder mounted):

    docker compose -f docker-compose.app.yml run --rm analyzer \\
        python -m experiments.scenarios run [--only payment-failure,ad-failure] \\
        [--fault 240] [--cooldown 300] [--baseline 120]

Every scenario flag is switched back off when the run ends, fails or is interrupted.
"""

from __future__ import annotations

import argparse
import signal
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from analysis.flags import FlagStore
from common.config import get_settings, setup_logging

log = setup_logging("scenarios")
RUNS = "experiment_runs"


@dataclass(frozen=True)
class Scenario:
    name: str
    flag: str
    variant: str
    culprit: str  # service where the fault is injected (expected root cause)
    expected_services: tuple[str, ...]  # services on which an incident counts as a detection
    keywords: tuple[str, ...]  # words an accurate root-cause analysis should mention
    description: str


SCENARIOS: list[Scenario] = [
    Scenario("payment-failure", "paymentFailure", "100%", "payment",
             ("payment", "checkout", "frontend"), ("payment", "token"),
             "Every payment charge fails (invalid token)"),
    Scenario("payment-unreachable", "paymentUnreachable", "on", "payment",
             ("payment", "checkout", "frontend"), ("payment", "unreachable", "unavailable"),
             "Checkout cannot reach the payment service"),
    Scenario("ad-failure", "adFailure", "on", "ad",
             ("ad", "frontend"), ("ad",),
             "The ad service fails a share of GetAds requests"),
    Scenario("cart-failure", "cartFailure", "100%", "cart",
             ("cart", "checkout", "frontend"), ("cart",),
             "The cart service fails its requests"),
    Scenario("product-catalog-failure", "productCatalogFailure", "on", "product-catalog",
             ("product-catalog", "frontend", "checkout", "recommendation"),
             ("product-catalog", "product catalog", "GetProduct"),
             "The product catalog fails for one product"),
    Scenario("image-slow-load", "imageSlowLoad", "5sec", "image-provider",
             ("image-provider", "frontend-proxy", "frontend"), ("image",),
             "Images are served 5 s late"),
]


def get(name: str) -> Scenario:
    for s in SCENARIOS:
        if s.name == name:
            return s
    raise KeyError(name)


def _now() -> datetime:
    return datetime.now(UTC)


class Runner:
    def __init__(self, flags: FlagStore, runs_collection: Any) -> None:
        self.flags = flags
        self.runs = runs_collection
        self.enabled: set[str] = set()

    def restore(self) -> None:
        if self.enabled:
            previous = self.flags.disable(sorted(self.enabled))
            log.info("flags switched back off: %s", previous or "already off")
            self.enabled.clear()

    def run(self, scenarios: list[Scenario], fault_s: int, cooldown_s: int, baseline_s: int,
            sleep=time.sleep) -> str:
        if not self.flags.available():
            raise FileNotFoundError(f"demo flag file not found at {self.flags.path}")
        already = {k: v for k, v in self.flags.active().items()
                   if k in {s.flag for s in scenarios}}
        if already:
            raise RuntimeError(f"scenario flags already on, switch them off first: {already}")
        run_id = f"run-{_now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
        self.runs.insert_one({
            "_id": run_id, "started_at": _now(), "finished_at": None, "status": "running",
            "params": {"fault_s": fault_s, "cooldown_s": cooldown_s, "baseline_s": baseline_s},
            "scenarios": [],
        })
        status = "failed"
        try:
            log.info("%s: baseline %ss without faults", run_id, baseline_s)
            sleep(baseline_s)
            for i, sc in enumerate(scenarios, 1):
                log.info("[%d/%d] %s: %s=%s for %ss", i, len(scenarios), sc.name, sc.flag,
                         sc.variant, fault_s)
                self.flags.enable(sc.flag, sc.variant)
                self.enabled.add(sc.flag)
                on_at = _now()
                sleep(fault_s)
                self.flags.disable([sc.flag])
                self.enabled.discard(sc.flag)
                off_at = _now()
                record = asdict(sc) | {"on_at": on_at, "off_at": off_at}
                self.runs.update_one({"_id": run_id}, {"$push": {"scenarios": record}})
                log.info("[%d/%d] %s off, cooldown %ss", i, len(scenarios), sc.name, cooldown_s)
                sleep(cooldown_s)
            status = "finished"
            return run_id
        except KeyboardInterrupt:
            status = "interrupted"
            raise
        finally:
            self.restore()
            self.runs.update_one({"_id": run_id},
                                 {"$set": {"finished_at": _now(), "status": status}})
            log.info("%s %s", run_id, status)


def _interrupt(*_: object) -> None:
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list the scenarios")
    run = sub.add_parser("run", help="run scenarios against the live demo")
    run.add_argument("--only", help="comma-separated scenario names (default: all)")
    run.add_argument("--fault", type=int, default=240, help="seconds with the flag on")
    run.add_argument("--cooldown", type=int, default=300, help="seconds between scenarios")
    run.add_argument("--baseline", type=int, default=120, help="fault-free seconds first")
    args = parser.parse_args(argv)

    if args.cmd == "list":
        for s in SCENARIOS:
            print(f"{s.name:24} {s.flag}={s.variant:6} culprit={s.culprit:16} {s.description}")
        return

    chosen = [get(n.strip()) for n in args.only.split(",")] if args.only else SCENARIOS
    from storage import mongodb

    runner = Runner(FlagStore(get_settings().demo_flagd_file), mongodb.get_db()[RUNS])
    signal.signal(signal.SIGTERM, _interrupt)  # `docker stop` also restores the flags
    total = args.baseline + len(chosen) * (args.fault + args.cooldown)
    log.info("running %d scenario(s), about %d min", len(chosen), round(total / 60))
    try:
        run_id = runner.run(chosen, args.fault, args.cooldown, args.baseline)
    except KeyboardInterrupt:
        sys.exit(130)
    print(f"done: python -m experiments.evaluation {run_id}")


if __name__ == "__main__":
    main()
