"""Detection quality: compare incidents to the fault-injection runs (ground truth).

An experiment (from experiments/scenarios.py) is DETECTED when an incident is raised on
its target service, or on one of the services it is expected to affect, between the start
of the fault and `grace_s` after its end. Incidents outside every fault window (plus grace)
are FALSE POSITIVES, counted over the whole evaluation period (baseline runs included).

  python -m experiments.evaluation --hours 24             # print the report
  python -m experiments.evaluation --since 2026-12-05T08:00 --out benchmarks/results

Outputs a Markdown table (per scenario: detected, time to detect, which metric fired) plus
precision, recall and mean time to detect, and the same data as CSV and JSON.

Two further columns judge the analysis and action engine on the matching incidents:
- ROOT CAUSE NAMED: an LLM report (not the offline fallback) names the target service in
  its root-cause section;
- REMEDIATION PROPOSED: an incident proposes `disable_feature_flags` for the injected flag.
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_GRACE_S = 120  # a KPI window closes ~50 s after its start, the detector adds ~15 s
ROOT_CAUSE_SECTION_CHARS = 1500


def root_cause_section(report: str) -> str:
    """Lower-cased root-cause part of a Markdown report (whole report without such heading)."""
    text = report.lower()
    start = text.find("root cause")
    if start < 0:
        return text
    end = text.find("\n#", start + len("root cause"))
    return text[start : end if end > 0 else start + ROOT_CAUSE_SECTION_CHARS]


def names_service(report: str | None, service: str) -> bool:
    """True if the report's root-cause section names `service` (product-catalog, product
    catalog and productcatalog all count)."""
    if not report or not service:
        return False
    section = root_cause_section(report)
    variants = {service, service.replace("-", " "), service.replace("-", "")}
    return any(v.lower() in section for v in variants)


def proposes_flag_rollback(incident: dict, flag: str) -> bool:
    return any(
        a.get("kind") == "disable_feature_flags"
        and flag in (a.get("params") or {}).get("flags", [])
        for a in incident.get("actions") or []
    )


def precision_recall(tp: int, fp: int, fn: int) -> tuple[float, float]:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return precision, recall


def _ts(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    dt = datetime.fromisoformat(str(value))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@dataclass
class ExperimentResult:
    scenario: str
    target_service: str
    start: datetime
    end: datetime
    detected: bool = False
    exact_target: bool = False  # first matching incident is on the target service itself
    time_to_detect_s: float | None = None
    first_service: str | None = None
    first_metric: str | None = None
    matching_incidents: int = 0
    expected_metric_hit: bool = False
    root_cause_named: bool = False  # an LLM report names the target in its root-cause section
    remediation_proposed: bool = False  # disable_feature_flags proposed for the injected flag


@dataclass
class Report:
    since: datetime
    until: datetime
    grace_s: int
    experiments: list[ExperimentResult] = field(default_factory=list)
    true_positives: int = 0  # incidents explained by a fault
    false_positives: int = 0
    false_negatives: int = 0  # faults with no incident
    detected: int = 0
    precision: float = 0.0
    recall: float = 0.0
    mean_time_to_detect_s: float | None = None
    root_cause_rate: float | None = None  # over detected faults
    remediation_rate: float | None = None  # over detected faults
    false_positive_incidents: list[dict] = field(default_factory=list)


def _end(exp: dict) -> datetime:
    if exp.get("end"):
        return _ts(exp["end"])
    return _ts(exp["start"]) + timedelta(seconds=exp.get("duration_s") or 300)


def evaluate(
    experiments: list[dict],
    incidents: list[dict],
    since: datetime,
    until: datetime,
    grace_s: int = DEFAULT_GRACE_S,
) -> Report:
    """Pure function: match incidents to fault windows."""
    grace = timedelta(seconds=grace_s)
    faults = [  # runs of scenarios outside the frozen suite (in_suite false) are not scored
        e
        for e in experiments
        if e.get("flag")
        and e.get("start")
        and e.get("in_suite", True)
        and e.get("status") != "invalid"  # closed by hand after a failed run: not scored
    ]
    report = Report(since=since, until=until, grace_s=grace_s)
    explained: set[int] = set()

    for exp in faults:
        start, end = _ts(exp["start"]), _end(exp)
        targets = {exp.get("target_service")} | set(exp.get("also_affected") or [])
        res = ExperimentResult(exp["scenario"], exp.get("target_service", "?"), start, end)
        matches = [
            (i, inc)
            for i, inc in enumerate(incidents)
            if inc.get("service") in targets and start <= _ts(inc["created_at"]) <= end + grace
        ]
        if matches:
            explained.update(i for i, _ in matches)
            first = min((inc for _, inc in matches), key=lambda x: _ts(x["created_at"]))
            res.detected = True
            res.matching_incidents = len(matches)
            res.first_service = first.get("service")
            res.first_metric = first.get("metric")
            res.exact_target = first.get("service") == exp.get("target_service")
            res.time_to_detect_s = (_ts(first["created_at"]) - start).total_seconds()
            expected = set(exp.get("expected_metrics") or [])
            res.expected_metric_hit = any(
                inc.get("service") == exp.get("target_service") and inc.get("metric") in expected
                for _, inc in matches
            )
            res.root_cause_named = any(
                not inc.get("offline_report")
                and names_service(inc.get("report"), exp.get("target_service", ""))
                for _, inc in matches
            )
            res.remediation_proposed = any(
                proposes_flag_rollback(inc, exp["flag"]) for _, inc in matches
            )
        report.experiments.append(res)

    windows = [(_ts(e["start"]), _end(e) + grace) for e in faults]
    for i, inc in enumerate(incidents):
        if i in explained:
            continue
        t = _ts(inc["created_at"])
        if any(a <= t <= b for a, b in windows):
            continue  # during a fault, on a service not listed as affected: not counted
        report.false_positive_incidents.append(
            {
                "time": t.isoformat(),
                "service": inc.get("service"),
                "metric": inc.get("metric"),
                "value": inc.get("value"),
                "zscore": inc.get("zscore"),
            }
        )

    report.true_positives = len(explained)
    report.false_positives = len(report.false_positive_incidents)
    report.detected = sum(r.detected for r in report.experiments)
    report.false_negatives = len(report.experiments) - report.detected
    # precision is measured over incidents, recall over faults
    report.precision, _ = precision_recall(report.true_positives, report.false_positives, 0)
    _, report.recall = precision_recall(report.detected, 0, report.false_negatives)
    delays = [r.time_to_detect_s for r in report.experiments if r.time_to_detect_s is not None]
    report.mean_time_to_detect_s = sum(delays) / len(delays) if delays else None
    hits = [r for r in report.experiments if r.detected]
    if hits:
        report.root_cause_rate = sum(r.root_cause_named for r in hits) / len(hits)
        report.remediation_rate = sum(r.remediation_proposed for r in hits) / len(hits)
    return report


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x:.0%}"


def to_markdown(r: Report) -> str:
    lines = [
        f"## Detection quality ({r.since:%Y-%m-%d %H:%M} -> {r.until:%Y-%m-%d %H:%M} UTC, "
        f"grace {r.grace_s} s)",
        "",
        "| Scenario | Target | Detected | Time to detect | First incident | On target "
        "| Expected metric | Root cause named | Remediation proposed |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for e in r.experiments:
        ttd = f"{e.time_to_detect_s:.0f} s" if e.time_to_detect_s is not None else "-"
        first = f"{e.first_service}/{e.first_metric}" if e.detected else "-"
        lines.append(
            f"| {e.scenario} | {e.target_service} | {'yes' if e.detected else '**no**'} | {ttd} "
            f"| {first} | {'yes' if e.exact_target else 'no'} "
            f"| {'yes' if e.expected_metric_hit else 'no'} "
            f"| {'yes' if e.root_cause_named else 'no'} "
            f"| {'yes' if e.remediation_proposed else 'no'} |"
        )
    mttd = f"{r.mean_time_to_detect_s:.0f} s" if r.mean_time_to_detect_s is not None else "-"
    lines += [
        "",
        f"- Faults: {len(r.experiments)}, detected {r.detected} -> **recall {r.recall:.0%}**",
        f"- Incidents explained by a fault: {r.true_positives}, false positives: "
        f"{r.false_positives} -> **precision {r.precision:.0%}**",
        f"- Mean time to detect: **{mttd}**",
        f"- Of the detected faults: root cause named by the LLM report in "
        f"**{_pct(r.root_cause_rate)}**, flag rollback proposed in **{_pct(r.remediation_rate)}**",
    ]
    if r.false_positive_incidents:
        lines += ["", "False positives:", ""]
        lines += [
            f"- {f['time']} {f['service']}/{f['metric']} = {f['value']} (z={f['zscore']})"
            for f in r.false_positive_incidents[:30]
        ]
    return "\n".join(lines) + "\n"


def write_outputs(r: Report, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = r.until.strftime("%Y%m%d-%H%M")
    md = out_dir / f"detection-{stamp}.md"
    md.write_text(to_markdown(r), encoding="utf-8")
    csv_path = out_dir / f"detection-{stamp}.csv"
    rows = [asdict(e) for e in r.experiments]
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["scenario"])
        w.writeheader()
        w.writerows(rows)
    js = out_dir / f"detection-{stamp}.json"
    js.write_text(json.dumps(asdict(r), default=str, indent=2), encoding="utf-8")
    return [md, csv_path, js]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--hours", type=float, default=24, help="evaluate the last N hours")
    ap.add_argument("--since", help="ISO start time (UTC), overrides --hours")
    ap.add_argument("--until", help="ISO end time (UTC), default now")
    ap.add_argument("--grace", type=int, default=DEFAULT_GRACE_S)
    ap.add_argument("--out", help="also write .md/.csv/.json to this folder")
    a = ap.parse_args(argv)

    from storage import mongodb

    until = _ts(a.until) if a.until else datetime.now(UTC)
    since = _ts(a.since) if a.since else until - timedelta(hours=a.hours)
    report = evaluate(
        mongodb.list_experiments(since, until),
        mongodb.incidents_between(since, until),
        since,
        until,
        a.grace,
    )
    print(to_markdown(report))
    if a.out:
        for p in write_outputs(report, Path(a.out)):
            print("wrote", p)


if __name__ == "__main__":
    main()
