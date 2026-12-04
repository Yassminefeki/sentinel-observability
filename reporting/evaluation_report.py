"""Build docs/evaluation.md and its chart from a measured evaluation run (task 7).

Input: the `detection-<stamp>.json` written by `experiments.evaluation --out` after the
measurement session. Nothing is invented: every number on the page comes from that file,
and the page names the file and the commit the run was measured on.

    python -m reporting.evaluation_report benchmarks/results/detection-20261210-1830.json \
        --commit 09c6130 --incidents-from-db

Writes docs/evaluation.md and docs/evaluation/time-to-detect.svg (standard library only).
With --incidents-from-db it also reads the run's incidents from MongoDB (same .env as the
app services) and counts LLM reports against offline fallbacks.
"""

from __future__ import annotations

import argparse
import json
from html import escape
from pathlib import Path
from typing import Any

DOCS = Path("docs")
CHART = "evaluation/time-to-detect.svg"

# Reference palette (dataviz skill): one series, validated in both modes.
STYLE = """
  .surface { fill: #fcfcfb; } .bar { fill: #2a78d6; } .grid { stroke: #e1e0d9; }
  .axis { stroke: #c3c2b7; } .t1 { fill: #0b0b0b; } .t2 { fill: #52514e; } .t3 { fill: #898781; }
  @media (prefers-color-scheme: dark) {
    .surface { fill: #1a1a19; } .bar { fill: #3987e5; } .grid { stroke: #2c2c2a; }
    .axis { stroke: #383835; } .t1 { fill: #f0efec; } .t2 { fill: #c3c2b7; } .t3 { fill: #898781; }
  }
  text { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; font-size: 12px; }
"""


class EvaluationError(ValueError):
    pass


def load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "experiments" not in data:
        raise EvaluationError(f"{path} is not an evaluation report (no 'experiments')")
    if not data["experiments"]:
        raise EvaluationError(f"{path} has no experiments: nothing was measured")
    return data


def _ticks(top: float) -> list[int]:
    """Round tick values (seconds) covering 0..top, about five of them."""
    for step in (15, 30, 60, 120, 300, 600, 900, 1800):
        if top / step <= 6:
            break
    return list(range(0, int(top // step + 2) * step, step))


def _duration(seconds: float) -> str:
    seconds = round(seconds)
    return f"{seconds} s" if seconds < 120 else f"{seconds // 60} min {seconds % 60:02d} s"


def time_to_detect_svg(experiments: list[dict[str, Any]]) -> str:
    """Horizontal bars, one per scenario, sorted by time to detect; misses are labelled."""
    rows = sorted(
        experiments,
        key=lambda e: (e.get("time_to_detect_s") is None, e.get("time_to_detect_s") or 0),
    )
    detected = [e["time_to_detect_s"] for e in rows if e.get("time_to_detect_s") is not None]
    ticks = _ticks(max(detected, default=60))
    names = [f"{e.get('scenario')} ({e.get('target_service')})" for e in rows]
    # ~7 px per character at 12 px, plus the gap to the axis
    label_w = max(120, 7 * max(map(len, names), default=10) + 24)
    plot_w, row_h, bar_h, top, bottom = 440, 32, 18, 44, 40
    width = label_w + plot_w + 90
    height = top + row_h * len(rows) + bottom
    x = lambda s: label_w + plot_w * s / ticks[-1]  # noqa: E731

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" '
        'aria-labelledby="title desc">',
        '<title id="title">Time to detect per scenario</title>',
        f'<desc id="desc">{len(detected)} of {len(rows)} faults detected; bars show seconds '
        "from fault start to the first matching incident.</desc>",
        f"<style>{STYLE}</style>",
        f'<rect class="surface" width="{width}" height="{height}" rx="8"/>',
        '<text class="t1" x="16" y="24" font-weight="600" font-size="14">'
        "Time to detect per scenario</text>",
    ]
    axis_y = top + row_h * len(rows)
    for t in ticks:
        out.append(
            f'<line class="grid" x1="{x(t):.1f}" x2="{x(t):.1f}" y1="{top - 6}" '
            f'y2="{axis_y}" stroke-width="1"/>'
        )
        out.append(
            f'<text class="t3" x="{x(t):.1f}" y="{axis_y + 16}" text-anchor="middle">'
            f"{t // 60 if t >= 120 else t}{' min' if t >= 120 else ' s'}</text>"
        )
    out.append(
        f'<line class="axis" x1="{label_w}" x2="{label_w}" y1="{top - 6}" y2="{axis_y}" '
        'stroke-width="1"/>'
    )
    for i, e in enumerate(rows):
        cy = top + row_h * i + row_h / 2
        name = escape(f"{e.get('scenario')} ({e.get('target_service')})")
        out.append(
            f'<text class="t2" x="{label_w - 10}" y="{cy + 4:.1f}" text-anchor="end">{name}</text>'
        )
        ttd = e.get("time_to_detect_s")
        if ttd is None:
            out.append(
                f'<text class="t3" x="{label_w + 8}" y="{cy + 4:.1f}" font-style="italic">'
                "not detected</text>"
            )
            continue
        w = max(2.0, x(ttd) - label_w)
        r = min(4.0, w / 2)
        y0, y1 = cy - bar_h / 2, cy + bar_h / 2
        # square at the baseline, 4 px rounded at the data end
        path = (
            f"M{label_w},{y0:.1f} H{label_w + w - r:.1f} Q{label_w + w:.1f},{y0:.1f} "
            f"{label_w + w:.1f},{y0 + r:.1f} V{y1 - r:.1f} Q{label_w + w:.1f},{y1:.1f} "
            f"{label_w + w - r:.1f},{y1:.1f} H{label_w} Z"
        )
        tip = escape(
            f"{e.get('scenario')}: detected after {_duration(ttd)} on "
            f"{e.get('first_service')}/{e.get('first_metric')}"
        )
        out.append(f'<path class="bar" d="{path}"><title>{tip}</title></path>')
        out.append(
            f'<text class="t1" x="{label_w + w + 6:.1f}" y="{cy + 4:.1f}">{_duration(ttd)}</text>'
        )
    out.append("</svg>")
    return "\n".join(out) + "\n"


def _pct(value: Any) -> str:
    return "-" if value is None else f"{value:.0%}"


def _yes(value: Any) -> str:
    return "yes" if value else "no"


OFFLINE_PREFIX = "[offline fallback report"


def report_sources(incidents: list[dict[str, Any]]) -> dict[str, Any]:
    """How the incidents of the run were analysed: real LLM report, offline fallback (with
    its reason, e.g. the Groq rate limit), or no report yet."""
    llm = offline = pending = 0
    reasons: dict[str, int] = {}
    for inc in incidents:
        report = inc.get("report") or ""
        if not report:
            pending += 1
        elif inc.get("offline_report") or report.startswith(OFFLINE_PREFIX):
            offline += 1
            first = report.split("\n", 1)[0]
            reason = first.removeprefix(OFFLINE_PREFIX).strip(" -]") or "unknown"
            reasons[reason] = reasons.get(reason, 0) + 1
        else:
            llm += 1
    return {
        "total": len(incidents),
        "llm": llm,
        "offline": offline,
        "pending": pending,
        "reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
    }


def _sources_section(src: dict[str, Any] | None) -> list[str]:
    if src is None:
        return [
            "",
            "AI report sources: not counted (run the generator with `--incidents-from-db`).",
        ]
    lines = [
        "",
        "## AI report sources",
        "",
        f"Of the {src['total']} incidents raised during the run: **{src['llm']}** analysed by "
        f"the LLM, **{src['offline']}** with the offline fallback, {src['pending']} not "
        "analysed. *Root cause named* counts LLM reports only, so it is measured over the "
        "faults whose incidents got one.",
    ]
    if src["reasons"]:
        lines += ["", "| Fallback reason | Incidents |", "|---|---|"]
        lines += [f"| {r} | {n} |" for r, n in src["reasons"].items()]
    return lines


def markdown(
    data: dict[str, Any], source: str, commit: str, sources: dict[str, Any] | None = None
) -> str:
    exps = data["experiments"]
    mttd = data.get("mean_time_to_detect_s")
    lines = [
        "# Evaluation results",
        "",
        "> Generated by `python -m reporting.evaluation_report` from "
        f"`{source}` (measured on commit `{commit}`). Do not edit by hand: re-run the "
        "generator on a new evaluation file instead.",
        "",
        f"Window: {data.get('since')} → {data.get('until')} UTC, grace "
        f"{data.get('grace_s')} s after each fault.",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Faults detected (recall) | {data.get('detected')}/{len(exps)} = "
        f"{_pct(data.get('recall'))} |",
        f"| Precision over incidents | {data.get('true_positives')} explained by a fault, "
        f"{data.get('false_positives')} false positives = {_pct(data.get('precision'))} |",
        f"| Mean time to detect | {_duration(mttd) if mttd is not None else '-'} |",
        f"| Root cause named by the LLM report | {_pct(data.get('root_cause_rate'))} of "
        "detected faults |",
        f"| Flag rollback proposed | {_pct(data.get('remediation_rate'))} of detected faults |",
        "",
        f"![Time to detect per scenario]({CHART})",
        "",
        "## Per scenario",
        "",
        "| Scenario | Target | Detected | Time to detect | First incident | On target "
        "| Root cause named | Rollback proposed |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for e in exps:
        ttd = e.get("time_to_detect_s")
        first = f"{e.get('first_service')}/{e.get('first_metric')}" if e.get("detected") else "-"
        lines.append(
            f"| {e.get('scenario')} | {e.get('target_service')} | "
            f"{_yes(e.get('detected')) if e.get('detected') else '**no**'} | "
            f"{_duration(ttd) if ttd is not None else '-'} | {first} | "
            f"{_yes(e.get('exact_target'))} | {_yes(e.get('root_cause_named'))} | "
            f"{_yes(e.get('remediation_proposed'))} |"
        )
    lines += _sources_section(sources)
    fps = data.get("false_positive_incidents") or []
    if fps:
        lines += ["", f"## False positives ({len(fps)})", ""]
        lines += [
            f"- {f.get('time')} {f.get('service')}/{f.get('metric')} = {f.get('value')} "
            f"(z={f.get('zscore')})"
            for f in fps[:30]
        ]
    return "\n".join(lines) + "\n"


def build(
    source: Path,
    commit: str,
    docs: Path = DOCS,
    incidents: list[dict[str, Any]] | None = None,
) -> list[Path]:
    """`incidents`: the run's incidents (from MongoDB), to count LLM vs fallback reports."""
    if not commit.strip():
        raise EvaluationError("the commit hash of the measured run is required (--commit)")
    data = load(source)
    chart = docs / CHART
    chart.parent.mkdir(parents=True, exist_ok=True)
    chart.write_text(time_to_detect_svg(data["experiments"]), encoding="utf-8")
    page = docs / "evaluation.md"
    sources = report_sources(incidents) if incidents is not None else None
    page.write_text(markdown(data, source.as_posix(), commit.strip(), sources), encoding="utf-8")
    return [page, chart]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("source", type=Path, help="detection-<stamp>.json from the evaluation")
    ap.add_argument("--commit", required=True, help="commit hash the run was measured on")
    ap.add_argument("--docs", type=Path, default=DOCS)
    ap.add_argument(
        "--incidents-from-db",
        action="store_true",
        help="read the run's incidents from MongoDB to count LLM vs fallback reports",
    )
    a = ap.parse_args(argv)
    incidents = None
    if a.incidents_from_db:
        from datetime import datetime

        from storage import mongodb

        data = load(a.source)
        since, until = (datetime.fromisoformat(str(data[k])) for k in ("since", "until"))
        incidents = mongodb.incidents_between(since, until)
    for path in build(a.source, a.commit, a.docs, incidents):
        print("wrote", path)


if __name__ == "__main__":
    main()
