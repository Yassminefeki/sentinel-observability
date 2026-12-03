"""Evaluate a scenario run: detection, delay, false alarms, root cause and remediation.

    docker compose -f docker-compose.app.yml run --rm analyzer \\
        python -m experiments.evaluation [RUN_ID] [--markdown FILE]

Without RUN_ID the latest run is used. Definitions (per scenario window
[flag on, flag off + GRACE]):
- detection: an incident on one of the scenario's expected services;
- delay: first such incident's creation time minus the time the flag went on;
- false alarm: any other incident during the run (wrong service, or outside every window);
- root cause correct: an analysis report of a detecting incident names the culprit
  (service name or keyword) in its root-cause section;
- remediation proposed: a detecting incident proposes disable_feature_flags for the flag.
"""

from __future__ import annotations

import argparse
import statistics
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

GRACE = timedelta(seconds=120)


def precision_recall(tp: int, fp: int, fn: int) -> tuple[float, float]:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return precision, recall


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def root_cause_section(report: str) -> str:
    """The report's root-cause part (whole report if there is no such heading)."""
    lower = report.lower()
    start = lower.find("root cause")
    if start < 0:
        return lower
    end = lower.find("\n#", start + 10)
    return lower[start:end if end > 0 else start + 1500]


def mentions_culprit(report: str | None, culprit: str, keywords: tuple[str, ...]) -> bool:
    if not report:
        return False
    text = root_cause_section(report)
    names = {culprit, culprit.replace("-", " "), culprit.replace("-", ""), *keywords}
    return any(n.lower() in text for n in names)


@dataclass
class ScenarioResult:
    name: str
    flag: str
    culprit: str
    detected: bool = False
    delay_s: float | None = None
    first_service: str | None = None
    detecting_incidents: int = 0
    root_cause_ok: bool = False
    remediation_ok: bool = False
    incidents: list[str] = field(default_factory=list)


@dataclass
class RunResult:
    run_id: str
    scenarios: list[ScenarioResult]
    false_alarms: list[dict[str, Any]]
    total_incidents: int

    @property
    def tp_incidents(self) -> int:
        return sum(s.detecting_incidents for s in self.scenarios)

    @property
    def detected(self) -> int:
        return sum(s.detected for s in self.scenarios)

    def summary(self) -> dict[str, Any]:
        delays = [s.delay_s for s in self.scenarios if s.delay_s is not None]
        # recall is per scenario (was the fault noticed?), precision per incident (was the
        # alert about a real fault?), so they come from different counts
        recall = precision_recall(self.detected, 0, len(self.scenarios) - self.detected)[1]
        precision = precision_recall(self.tp_incidents, len(self.false_alarms), 0)[0]
        n = len(self.scenarios) or 1
        return {
            "scenarios": len(self.scenarios),
            "detected": self.detected,
            "recall": recall,
            "incident_precision": precision,
            "false_alarms": len(self.false_alarms),
            "median_delay_s": statistics.median(delays) if delays else None,
            "max_delay_s": max(delays) if delays else None,
            "root_cause_accuracy": sum(s.root_cause_ok for s in self.scenarios) / n,
            "remediation_rate": sum(s.remediation_ok for s in self.scenarios) / n,
        }


def evaluate_run(run: dict[str, Any], incidents: list[dict[str, Any]]) -> RunResult:
    """Pure scoring of one run document against the incidents created during it."""
    results: list[ScenarioResult] = []
    claimed: set[str] = set()
    for sc in run.get("scenarios", []):
        on_at, off_at = _utc(sc["on_at"]), _utc(sc["off_at"])
        res = ScenarioResult(sc["name"], sc["flag"], sc["culprit"])
        window = [
            i for i in incidents
            if on_at <= _utc(i["created_at"]) <= off_at + GRACE
            and i.get("service") in sc["expected_services"]
        ]
        window.sort(key=lambda i: _utc(i["created_at"]))
        for inc in window:
            claimed.add(inc["id"])
            res.incidents.append(f"{inc['service']}/{inc['metric']}")
            res.detecting_incidents += 1
            if mentions_culprit(inc.get("report"), sc["culprit"], tuple(sc.get("keywords", ()))):
                res.root_cause_ok = True
            for a in inc.get("actions") or []:
                if a.get("kind") == "disable_feature_flags" and sc["flag"] in (
                    a.get("params") or {}
                ).get("flags", []):
                    res.remediation_ok = True
        if window:
            res.detected = True
            res.first_service = window[0]["service"]
            res.delay_s = (_utc(window[0]["created_at"]) - on_at).total_seconds()
        results.append(res)
    false_alarms = [
        {"service": i.get("service"), "metric": i.get("metric"),
         "created_at": _utc(i["created_at"]).strftime("%H:%M:%S"),
         "method": i.get("detection_method")}
        for i in incidents if i["id"] not in claimed
    ]
    return RunResult(run["_id"], results, false_alarms, len(incidents))


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x:.0%}"


def _s(x: float | None) -> str:
    return "-" if x is None else f"{x:.0f} s"


def to_markdown(result: RunResult, run: dict[str, Any]) -> str:
    s = result.summary()
    params = run.get("params", {})
    lines = [
        f"# Scenario evaluation: {result.run_id}",
        "",
        f"Run {run.get('status')} - started {_utc(run['started_at']):%Y-%m-%d %H:%M} UTC; "
        f"fault {params.get('fault_s')} s, cooldown {params.get('cooldown_s')} s, "
        f"baseline {params.get('baseline_s')} s; grace {int(GRACE.total_seconds())} s.",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Scenarios detected (recall) | {s['detected']}/{s['scenarios']} "
        f"({_pct(s['recall'])}) |",
        f"| Incident precision | {_pct(s['incident_precision'])} "
        f"({result.tp_incidents} relevant, {s['false_alarms']} false alarms) |",
        f"| Detection delay (median / max) | {_s(s['median_delay_s'])} / {_s(s['max_delay_s'])} |",
        f"| Root cause named by the LLM report | {_pct(s['root_cause_accuracy'])} |",
        f"| Correct remediation proposed | {_pct(s['remediation_rate'])} |",
        "",
        "| Scenario | Flag | Detected | Delay | First service | Incidents | Root cause | "
        "Remediation |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in result.scenarios:
        lines.append(
            f"| {r.name} | `{r.flag}` | {'yes' if r.detected else '**no**'} | {_s(r.delay_s)} | "
            f"{r.first_service or '-'} | {', '.join(r.incidents) or '-'} | "
            f"{'yes' if r.root_cause_ok else 'no'} | {'yes' if r.remediation_ok else 'no'} |"
        )
    if result.false_alarms:
        lines += ["", "False alarms:", ""]
        lines += [f"- {f['created_at']} {f['service']}/{f['metric']} ({f['method']})"
                  for f in result.false_alarms]
    return "\n".join(lines) + "\n"


def load(run_id: str | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    from storage import mongodb

    db = mongodb.get_db()
    runs = db["experiment_runs"]
    run = runs.find_one({"_id": run_id}) if run_id else runs.find_one(sort=[("started_at", -1)])
    if run is None:
        raise SystemExit(f"run not found: {run_id or '(no runs yet)'}")
    end = run.get("finished_at") or datetime.now(UTC)
    cur = db[mongodb.INCIDENTS].find(
        {"created_at": {"$gte": run["started_at"], "$lte": _utc(end) + GRACE}}
    )
    incidents = []
    for doc in cur:
        doc["id"] = str(doc.pop("_id"))
        incidents.append(doc)
    return run, incidents


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Evaluate a scenario run")
    parser.add_argument("run_id", nargs="?", help="run id (default: latest)")
    parser.add_argument("--markdown", help="also write the report to this file")
    args = parser.parse_args(argv)
    run, incidents = load(args.run_id)
    report = to_markdown(evaluate_run(run, incidents), run)
    print(report)
    if args.markdown:
        with open(args.markdown, "w") as fh:
            fh.write(report)


if __name__ == "__main__":
    main()
