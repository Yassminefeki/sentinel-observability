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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_FLAGD_FILE = "/flagd/demo.flagd.json"


@dataclass(frozen=True)
class Scenario:
    """One fault-injection scenario. The frozen specification lives here; `spec` prints it
    as the table in docs/experiments.md (a unit test keeps the two identical)."""

    name: str
    description: str
    flag: str  # flagd flag key ("" for the baseline run)
    variant: str  # variant switched on during the run
    target_service: str  # service whose KPIs should move first
    expected_metrics: tuple[str, ...]  # KPI(s) the detector should flag on the target
    duration_s: int = 300
    also_affected: tuple[str, ...] = field(default_factory=tuple)  # callers that may fail too
    expected_root_cause: str = ""  # what a correct analysis names
    expected_remediation: str = ""  # action the engine should propose
    cooldown_s: int = 600  # no-fault time after the run, before the next scenario
    in_suite: bool = True  # False: kept for manual runs, excluded from `suite` and the scores

    @property
    def detected_on(self) -> tuple[str, ...]:
        """Services where an incident counts as a detection (target first)."""
        return (self.target_service, *self.also_affected)


def _off(flag: str) -> str:
    return f"disable_feature_flags [{flag}]"


# Flag keys and variants verified against the demo's src/flagd/demo.flagd.json (3 Dec 2026).
SCENARIOS: list[Scenario] = [
    Scenario(
        "baseline",
        "Normal traffic, no fault: false-positive reference",
        "",
        "",
        "-",
        (),
        duration_s=3600,
        expected_root_cause="none (every incident is a false positive)",
        expected_remediation="none",
        cooldown_s=0,
    ),
    Scenario(
        "payment-failure",
        "payment fails 50 % of charge requests",
        "paymentFailure",
        "50%",
        "payment",
        ("error_rate",),
        also_affected=("checkout", "frontend"),
        expected_root_cause="payment rejects charges (paymentFailure)",
        expected_remediation=_off("paymentFailure"),
    ),
    Scenario(
        "payment-unreachable",
        "payment service unavailable",
        "paymentUnreachable",
        "on",
        "checkout",
        ("error_rate",),
        also_affected=("frontend",),
        expected_root_cause="checkout cannot reach payment (paymentUnreachable)",
        expected_remediation=_off("paymentUnreachable"),
    ),
    Scenario(
        "cart-failure",
        "cart fails 50 % of the time",
        "cartFailure",
        "50%",
        "cart",
        ("error_rate",),
        also_affected=("frontend", "checkout"),
        expected_root_cause="cart operations fail (cartFailure)",
        expected_remediation=_off("cartFailure"),
    ),
    Scenario(
        "ad-failure",
        "ad service fails",
        "adFailure",
        "on",
        "ad",
        ("error_rate",),
        also_affected=("frontend",),
        expected_root_cause="ad requests fail (adFailure)",
        expected_remediation=_off("adFailure"),
    ),
    Scenario(
        "ad-high-cpu",
        "high CPU load in the ad service",
        "adHighCpu",
        "on",
        "ad",
        ("p95_ms",),
        also_affected=("frontend",),
        expected_root_cause="ad is CPU-bound, latency rises (adHighCpu)",
        expected_remediation=_off("adHighCpu"),
    ),
    Scenario(
        "product-catalog-lock",
        "lock contention on the product catalog database",
        "productCatalogLockContention",
        "on",
        "product-catalog",
        ("p95_ms",),
        also_affected=("frontend", "recommendation", "checkout"),
        expected_root_cause="product-catalog requests wait on a lock "
        "(productCatalogLockContention)",
        expected_remediation=_off("productCatalogLockContention"),
    ),
    Scenario(
        "recommendation-cache",
        "recommendation cache failure",
        "recommendationCacheFailure",
        "on",
        "recommendation",
        ("p95_ms",),
        also_affected=("frontend",),
        expected_root_cause="recommendation cache broken, slower responses "
        "(recommendationCacheFailure)",
        expected_remediation=_off("recommendationCacheFailure"),
    ),
    Scenario(
        "shipping-slowdown",
        "international shipping responses delayed",
        "intlShippingSlowdown",
        "5sec",
        "shipping",
        ("p95_ms",),
        also_affected=("quote", "checkout", "frontend"),
        expected_root_cause="shipping quotes for international orders take 5 s "
        "(intlShippingSlowdown)",
        expected_remediation=_off("intlShippingSlowdown"),
    ),
    Scenario(
        "kafka-queue",
        "Kafka queue overload and consumer delay",
        "kafkaQueueProblems",
        "on",
        "accounting",
        ("p95_ms",),
        also_affected=("fraud-detection", "checkout"),
        expected_root_cause="Kafka consumers fall behind (kafkaQueueProblems)",
        expected_remediation=_off("kafkaQueueProblems"),
        # accounting and fraud-detection did not appear in the live service list on 3 Dec:
        # excluded from the suite until their presence is confirmed (docs/experiments.md)
        in_suite=False,
    ),
    Scenario(
        "homepage-flood",
        "load generator floods the home page",
        "loadGeneratorFloodHomepage",
        "on",
        "frontend",
        ("request_rate",),
        also_affected=("frontend-proxy", "product-catalog"),
        expected_root_cause="traffic surge on the home page (loadGeneratorFloodHomepage)",
        expected_remediation=_off("loadGeneratorFloodHomepage"),
    ),
]


def suite_scenarios() -> list[Scenario]:
    """Fault scenarios that make up the measured suite, in run order."""
    return [s for s in SCENARIOS if s.flag and s.in_suite]


def _minutes(seconds: int) -> str:
    return f"{seconds // 60} min" if seconds else "-"


def spec_table() -> str:
    """The frozen scenario specification as a Markdown table (docs/experiments.md)."""
    rows = [
        "| Scenario | Flag = variant | Target | Detected on | Expected KPI | Expected root cause "
        "| Expected remediation | Duration | Cooldown | In suite |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in SCENARIOS:
        flag = f"{s.flag} = {s.variant}" if s.flag else "-"
        rows.append(
            f"| {s.name} | {flag} | {s.target_service} | "
            f"{', '.join(s.detected_on) if s.flag else '-'} | "
            f"{', '.join(s.expected_metrics) or '-'} | {s.expected_root_cause} | "
            f"{s.expected_remediation} | {_minutes(s.duration_s)} | {_minutes(s.cooldown_s)} | "
            f"{'yes' if s.in_suite else '**no**'} |"
        )
    total = sum(s.duration_s + s.cooldown_s for s in suite_scenarios())
    rows += [
        "",
        f"Suite: {len(suite_scenarios())} fault scenarios, about "
        f"{total / 3600:.1f} h including cooldowns; baseline run separately "
        f"({_minutes(get('baseline').duration_s)}).",
    ]
    return "\n".join(rows) + "\n"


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
        "expected_root_cause": scenario.expected_root_cause,
        "expected_remediation": scenario.expected_remediation,
        "cooldown_s": scenario.cooldown_s,
        "in_suite": scenario.in_suite,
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
            try:
                store.update_experiment(exp_id, {"end": doc["end"], "status": status})
            except Exception as exc:  # data node unreachable: say how to close the record
                print(
                    f"WARNING: could not record the end of experiment {exp_id} ({exc}).\n"
                    f"  The flag was restored. Close the record when MongoDB is back:\n"
                    f"  python -m experiments.scenarios close {exp_id} --status {status} "
                    f"--end {doc['end'].isoformat()}",
                    file=sys.stderr,
                )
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


def suite(
    flags: FlagFile,
    gap_s: int | None,
    names: list[str] | None,
    duration_s: int | None,
    start_from: str | None = None,
) -> None:
    """Run the suite in order; each scenario is followed by its own cooldown (or `gap_s`).

    `start_from` resumes an interrupted suite at that scenario (the earlier ones are skipped).
    """
    chosen = [get(n) for n in names] if names else suite_scenarios()
    if start_from:
        order = [s.name for s in chosen]
        if start_from not in order:
            raise SystemExit(f"--from {start_from!r} is not in the run list: {', '.join(order)}")
        chosen = chosen[order.index(start_from) :]
    for i, s in enumerate(chosen):
        print(f"[{i + 1}/{len(chosen)}] ", end="")
        run(s, flags, duration_s)
        cooldown = s.cooldown_s if gap_s is None else gap_s
        if i < len(chosen) - 1 and cooldown:
            print(f"cool-down {cooldown} s (lets the baseline recover)")
            _countdown(cooldown)


def open_experiments(store: Any) -> list[dict]:
    """Experiment records that have no `end` (a run whose final write never happened)."""
    db = store.get_db()
    # {"end": None} matches a missing `end` and an explicit null
    return [store._out(d) for d in db[store.EXPERIMENTS].find({"end": None})]


def close_experiment(
    store: Any,
    experiment_id: str,
    status: str = "invalid",
    end: datetime | None = None,
    note: str | None = None,
) -> dict:
    """Give an open record its `end` (default start + duration_s) and a final status.

    `invalid` runs are kept for the record but not scored by experiments/evaluation.py.
    Only records without an `end` are changed.
    """
    from bson import ObjectId

    db = store.get_db()
    if not ObjectId.is_valid(experiment_id):
        raise SystemExit(
            f"{experiment_id!r} is not an experiment id (24 hex characters); "
            "run `close` without an id to list the open records"
        )
    rec = db[store.EXPERIMENTS].find_one({"_id": ObjectId(experiment_id)})
    if rec is None:
        raise SystemExit(f"no experiment {experiment_id}")
    if rec.get("end"):
        raise SystemExit(f"experiment {experiment_id} already has an end ({rec['end']})")
    start = rec["start"] if rec["start"].tzinfo else rec["start"].replace(tzinfo=UTC)
    fields: dict[str, Any] = {
        "end": end or start + timedelta(seconds=rec.get("duration_s") or 300),
        "status": status,
        "closed_manually_at": _now(),
    }
    if note:
        fields["note"] = note
    store.update_experiment(experiment_id, fields)
    return {"id": experiment_id, "scenario": rec.get("scenario"), **fields}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="show the scenarios")
    sub.add_parser("spec", help="print the frozen specification (Markdown table)")
    r = sub.add_parser("run", help="run one scenario")
    r.add_argument("name")
    s = sub.add_parser("suite", help="run several scenarios with a cool-down between them")
    s.add_argument("names", nargs="*", help="default: every scenario marked in_suite")
    s.add_argument(
        "--gap", type=int, help="seconds between scenarios (default: each one's cooldown)"
    )
    s.add_argument("--from", dest="start_from", help="resume an interrupted suite at this scenario")
    rs = sub.add_parser("restore", help="set every flag back to off")
    c = sub.add_parser("close", help="close an experiment record that has no end")
    c.add_argument("experiment_id", nargs="?", help="omit to list the open records")
    c.add_argument(
        "--status",
        default="invalid",
        choices=["invalid", "done", "interrupted", "failed"],
        help="invalid (default) = kept but not scored",
    )
    c.add_argument("--end", help="ISO end time (default: start + duration)")
    c.add_argument("--note", help="why it was closed by hand")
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
                mark = "" if sc.in_suite else "  (not in suite)"
                print(
                    f"{sc.name:<22} {flag:<36} {sc.target_service:<16} "
                    f"{','.join(sc.expected_metrics) or '-':<14} {sc.duration_s} s{mark}"
                )
        elif a.cmd == "spec":
            print(spec_table(), end="")
        elif a.cmd == "run":
            sc = get(a.name)
            flags = FlagFile(a.flagd_file) if sc.flag and not a.dry_run else None
            run(sc, flags, a.duration, a.variant, a.dry_run)
        elif a.cmd == "suite":
            suite(FlagFile(a.flagd_file), a.gap, a.names, a.duration, a.start_from)
        elif a.cmd == "close":
            store = _store()
            if store is None:
                sys.exit(1)
            if not a.experiment_id:
                for rec in open_experiments(store):
                    print(
                        f"{rec['id']}  {rec.get('scenario')}  start {rec.get('start')}  "
                        f"status {rec.get('status')}"
                    )
                return
            end = datetime.fromisoformat(a.end) if a.end else None
            if end and end.tzinfo is None:
                end = end.replace(tzinfo=UTC)
            print(close_experiment(store, a.experiment_id, a.status, end, a.note))
        elif a.cmd == "restore":
            print("reset to off:", FlagFile(a.flagd_file).reset_all() or "nothing to change")
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
