import json

import pytest

from reporting import evaluation_report as er

# Synthetic fixture shaped like experiments.evaluation's JSON: tests only, never published.
RUN = {
    "since": "2026-12-10 14:00:00+00:00",
    "until": "2026-12-10 16:30:00+00:00",
    "grace_s": 120,
    "experiments": [
        {
            "scenario": "payment-failure",
            "target_service": "payment",
            "detected": True,
            "exact_target": False,
            "time_to_detect_s": 116.0,
            "first_service": "checkout",
            "first_metric": "error_rate",
            "root_cause_named": True,
            "remediation_proposed": True,
        },
        {
            "scenario": "shipping-slowdown",
            "target_service": "shipping",
            "detected": False,
            "time_to_detect_s": None,
            "root_cause_named": False,
            "remediation_proposed": False,
        },
        {
            "scenario": "ad-failure",
            "target_service": "ad",
            "detected": True,
            "exact_target": True,
            "time_to_detect_s": 45.0,
            "first_service": "ad",
            "first_metric": "error_rate",
            "root_cause_named": False,
            "remediation_proposed": True,
        },
    ],
    "true_positives": 3,
    "false_positives": 1,
    "detected": 2,
    "precision": 0.75,
    "recall": 2 / 3,
    "mean_time_to_detect_s": 80.5,
    "root_cause_rate": 0.5,
    "remediation_rate": 1.0,
    "false_positive_incidents": [
        {
            "time": "2026-12-10 14:20:00",
            "service": "cart",
            "metric": "p95_ms",
            "value": 40,
            "zscore": 4.1,
        }
    ],
}


@pytest.fixture
def source(tmp_path):
    p = tmp_path / "detection-20261210-1630.json"
    p.write_text(json.dumps(RUN))
    return p


def test_build_writes_page_and_chart(source, tmp_path):
    docs = tmp_path / "docs"
    page, chart = er.build(source, "09c6130", docs)
    md = page.read_text()
    assert "measured on commit `09c6130`" in md and source.as_posix() in md
    assert "| Faults detected (recall) | 2/3 = 67% |" in md
    assert "1 false positives = 75%" in md
    assert "| Mean time to detect | 80 s |" in md
    assert "| shipping-slowdown | shipping | **no** | - | - |" in md
    assert "![Time to detect per scenario](evaluation/time-to-detect.svg)" in md
    assert "cart/p95_ms" in md
    svg = chart.read_text()
    assert svg.startswith("<svg") and svg.count('class="bar"') == 2  # one per detection
    assert "not detected" in svg and "prefers-color-scheme: dark" in svg


def test_bars_sorted_fastest_first_misses_last():
    svg = er.time_to_detect_svg(RUN["experiments"])
    order = [svg.index(name) for name in ("ad-failure", "payment-failure", "shipping-slowdown")]
    assert order == sorted(order)
    assert "1 min 56 s" not in svg and "116 s" in svg  # under 2 min stays in seconds


def test_refuses_to_invent_data(tmp_path, source):
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({**RUN, "experiments": []}))
    with pytest.raises(er.EvaluationError, match="nothing was measured"):
        er.build(empty, "09c6130", tmp_path)
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"rows": []}))
    with pytest.raises(er.EvaluationError):
        er.build(other, "09c6130", tmp_path)
    with pytest.raises(er.EvaluationError, match="commit"):
        er.build(source, " ", tmp_path)


def test_helpers():
    assert er._duration(45) == "45 s" and er._duration(150) == "2 min 30 s"
    assert er._ticks(116) == [0, 30, 60, 90, 120]
    assert er._ticks(1000)[-1] >= 1000
    svg = er.time_to_detect_svg(
        [{"scenario": "<x&y>", "target_service": "s", "time_to_detect_s": 10.0}]
    )
    assert "&lt;x&amp;y&gt;" in svg


INCIDENTS = [
    {"report": "## Summary\nPayment rejects charges", "offline_report": False},
    {"report": "## Summary\nslow ad", "offline_report": False},
    {
        "report": "[offline fallback report - LLM rate limit reached (HTTP 429), retry later]\n\nx",
        "offline_report": True,
    },
    {
        "report": "[offline fallback report - LLM rate limit reached (HTTP 429), retry later]\n",
        "offline_report": True,
    },
    {"report": "[offline fallback report - no LLM configured]\n"},  # older incident, no flag
    {"report": None},
]


def test_report_sources():
    src = er.report_sources(INCIDENTS)
    assert (src["total"], src["llm"], src["offline"], src["pending"]) == (6, 2, 3, 1)
    assert src["reasons"] == {
        "LLM rate limit reached (HTTP 429), retry later": 2,
        "no LLM configured": 1,
    }


def test_page_reports_llm_vs_fallback(source, tmp_path):
    page, _ = er.build(source, "09c6130", tmp_path / "docs", incidents=INCIDENTS)
    md = page.read_text()
    assert "**2** analysed by the LLM, **3** with the offline fallback, 1 not analysed" in md
    assert "| LLM rate limit reached (HTTP 429), retry later | 2 |" in md
    page, _ = er.build(source, "09c6130", tmp_path / "docs2")
    assert "not counted (run the generator with `--incidents-from-db`)" in page.read_text()
