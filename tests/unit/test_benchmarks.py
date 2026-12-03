import csv
import json

from benchmarks import report


def _k6(path, rate, med, p95, failed=0.0):
    # shape of `k6 run --summary-export`
    path.write_text(
        json.dumps(
            {
                "metrics": {
                    "http_req_duration": {
                        "avg": med,
                        "min": 1,
                        "med": med,
                        "max": p95 * 2,
                        "p(90)": p95 * 0.9,
                        "p(95)": p95,
                        "p(99)": p95 * 1.5,
                    },
                    "http_reqs": {"count": int(rate * 60), "rate": rate},
                    "http_req_failed": {"passes": 0, "fails": 100, "value": failed},
                }
            }
        )
    )


def test_report_tables(tmp_path):
    _k6(tmp_path / "e2-redis-10vu.json", 900, 2.1, 5.0)
    _k6(tmp_path / "e2-mongodb-10vu.json", 600, 3.4, 9.0, 0.01)
    _k6(tmp_path / "e2-redis-50vu.json", 2000, 4.0, 12.0)
    with open(tmp_path / "e6-monitor-20261205-1000.csv", "w", newline="") as f:
        w = csv.DictWriter(
            f, fieldnames=["time", "lag_sentinel-traces", "newest_span_age_s", "newest_kpi_age_s"]
        )
        w.writeheader()
        for i in range(20):
            w.writerow(
                {
                    "time": i,
                    "lag_sentinel-traces": i * 10,
                    "newest_span_age_s": 2 + i,
                    "newest_kpi_age_s": 40,
                }
            )
    text = report.build(tmp_path)
    assert "| 10 | redis | **900** | 2.1 | 5.0 | 7.5 | 0.00% |" in text
    assert "| 10 | mongodb | 600 | 3.4 | 9.0 | 13.5 | 1.00% |" in text
    assert "traces 190" in text and "| 20 |" in text
