from datetime import UTC, datetime, timedelta

from dashboard import view

NOW = datetime(2026, 12, 3, 16, 0, tzinfo=UTC)


def inc(**kw):
    base = {
        "id": "i1",
        "service": "checkout",
        "metric": "error_rate",
        "value": 0.6,
        "zscore": 0.0,
        "detection_method": "low_volume",
        "status": "open",
        "created_at": NOW - timedelta(minutes=3),
    }
    return base | kw


def test_ago_ranges_and_bad_input():
    assert view.ago(NOW - timedelta(seconds=45), NOW) == "45 s ago"
    assert view.ago(NOW - timedelta(minutes=3), NOW) == "3 min ago"
    assert view.ago(NOW - timedelta(hours=5), NOW) == "5 h ago"
    assert view.ago(NOW - timedelta(days=3), NOW) == "3 d ago"
    assert view.ago(NOW + timedelta(seconds=5), NOW) == "0 s ago"  # clock skew
    assert view.ago(None, NOW) == "-"
    assert view.ago("not a date", NOW) == "-"


def test_naive_and_iso_times_are_utc():
    assert view.clock(datetime(2026, 12, 3, 16, 9, 28)) == "16:09:28 UTC"
    assert view.clock("2026-12-03T16:09:28Z") == "16:09:28 UTC"
    assert view.clock(None) == "-"


def test_format_value_per_metric():
    assert view.format_value("error_rate", 0.5) == "50%"
    assert view.format_value("p95_ms", 412.4) == "412 ms"
    assert view.format_value("request_rate", 1.234) == "1.23/s"
    assert view.format_value("error_rate", None) == "-"


def test_detection_label():
    assert view.detection_label(inc()) == "low-volume error rule"
    assert view.detection_label(inc(detection_method="low_volume_latency")) == (
        "low-volume latency rule"
    )
    assert view.detection_label(inc(detection_method="zscore", zscore=4.26)) == ("z-score, z = 4.3")
    assert view.detection_label({"zscore": 3.5}) == "z-score, z = 3.5"  # old documents


def test_incident_title_never_fails_on_partial_documents():
    title = view.incident_title(inc(), NOW)
    assert "checkout" in title and "error rate 60%" in title and "3 min ago" in title
    assert view.incident_title({}, NOW).startswith("🔴 **?**")
    assert view.incident_title(inc(value=None, zscore=None), NOW)


def test_incident_title_without_age_is_stable():
    a = view.incident_title(inc(), NOW, with_age=False)
    b = view.incident_title(inc(), NOW + timedelta(minutes=10), with_age=False)
    assert a == b and "ago" not in a


def test_sort_incidents_unresolved_first_newest_first():
    rows = [
        inc(id="old-open", created_at=NOW - timedelta(hours=1)),
        inc(id="resolved", status="resolved", created_at=NOW),
        inc(id="new-open", created_at=NOW - timedelta(minutes=1)),
        inc(id="proposed", status="action_proposed", created_at=NOW),
        inc(id="no-date", created_at=None),
    ]
    order = [r["id"] for r in view.sort_incidents(rows)]
    assert order == ["new-open", "old-open", "no-date", "proposed", "resolved"]


def test_pending_operator_actions_ignores_resolved_and_automatic():
    rows = [
        inc(
            status="action_proposed",
            actions=[
                {"mode": "operator", "status": "proposed"},
                {"mode": "operator"},  # no status = proposed (old documents)
                {"mode": "operator", "status": "done"},
                {"mode": "auto", "status": "proposed"},
            ],
        ),
        inc(status="resolved", actions=[{"mode": "operator", "status": "proposed"}]),
    ]
    assert view.pending_operator_actions(rows) == 2


def test_consumer_state():
    now = 1_000_000.0
    assert view.consumer_state(None, now) == "down"
    assert view.consumer_state({"time": now - 10}, now) == "up"
    assert view.consumer_state({"time": now - 300}, now) == "stale"
    assert view.consumer_state({"time": "garbage"}, now) == "stale"


def test_audit_lines():
    t = NOW
    assert (
        view.audit_line(
            {
                "time": t,
                "actor": "operator:Yesmine",
                "action": "action.transition",
                "details": {"action_id": "a1", "from": "proposed", "to": "approved"},
            }
        )
        == "`16:00:00 UTC` **operator:Yesmine**: action `a1` proposed → approved"
    )
    line = view.audit_line(
        {
            "time": t,
            "actor": "analyzer",
            "action": "incident.update",
            "details": {"status": "action_proposed", "fields": ["actions", "report", "status"]},
        }
    )
    assert "incident updated (actions, report, status), status → action_proposed" in line
    assert "**?**" in view.audit_line({})


def test_incident_markers_only_for_the_service():
    rows = [
        inc(window_end=NOW - timedelta(minutes=4)),
        inc(service="payment"),
        inc(window_end=None, created_at=None),
        inc(window_end=None, metric="p95_ms", detection_method="low_volume_latency"),
    ]
    markers = view.incident_markers(rows, "checkout")
    assert [m["time"] for m in markers] == [NOW - timedelta(minutes=4), NOW - timedelta(minutes=3)]
    assert markers[1]["label"] == "p95 latency (low-volume latency rule)"


def test_demote_headings():
    md = "# Title\n## Summary\ntext with # hash\n###### tiny\n#nospace"
    assert view.demote_headings(md) == (
        "#### Title\n#### Summary\ntext with # hash\n###### tiny\n#nospace"
    )
    assert view.demote_headings(None) == ""
