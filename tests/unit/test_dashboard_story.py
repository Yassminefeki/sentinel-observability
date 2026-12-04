from datetime import UTC, datetime, timedelta

from dashboard import pipeline, story, view

T = datetime(2026, 12, 4, 21, 54, 0, tzinfo=UTC)


def incident(**kw):
    base = {
        "id": "i1",
        "service": "payment",
        "metric": "error_rate",
        "value": 0.5,
        "baseline_mean": 0.0,
        "baseline_sigma": 0.02,
        "zscore": 25.0,
        "window_start": T - timedelta(seconds=30),
        "window_end": T,
        "created_at": T + timedelta(seconds=36),
        "status": "action_proposed",
        "report": "## Summary\nPayment fails.\n## Probable root cause\nflag on.\n"
        "## Recommended actions\nDisable it.",
        "llm_model": "openai/gpt-oss-120b",
        "actions": [
            {"id": "a1", "kind": "notify", "mode": "automatic", "status": "done"},
            {
                "id": "a2",
                "kind": "disable_feature_flags",
                "mode": "operator",
                "status": "done",
                "result": "paymentFailure off",
            },
        ],
    }
    return base | kw


def audit_events():
    return [
        {
            "time": T + timedelta(seconds=44),
            "actor": "system",
            "action": "incident.update",
            "details": {"status": "action_proposed", "fields": ["report", "actions"]},
        },
        {
            "time": T + timedelta(seconds=120),
            "actor": "operator:yesmine",
            "action": "action.transition",
            "details": {"action_id": "a2", "from": "proposed", "to": "approved"},
        },
        {
            "time": T + timedelta(seconds=131),
            "actor": "analyzer",
            "action": "action.transition",
            "details": {"action_id": "a2", "from": "executing", "to": "done"},
        },
    ]


EXPERIMENT = {
    "scenario": "payment-failure",
    "flag": "paymentFailure",
    "variant": "50%",
    "target_service": "payment",
    "also_affected": ["checkout", "frontend"],
    "start": T - timedelta(seconds=90),
    "end": T + timedelta(minutes=4),
}


def test_timeline_tells_the_whole_story():
    steps = story.timeline(incident(), audit_events(), EXPERIMENT, T + timedelta(seconds=180))
    assert [s["key"] for s in steps] == [
        "fault",
        "detected",
        "evidence",
        "report",
        "proposed",
        "decided",
        "executed",
        "recovered",
    ]
    assert all(s["done"] for s in steps)
    decided = next(s for s in steps if s["key"] == "decided")
    assert decided["label"] == "Approved" and "operator:yesmine" in decided["detail"]
    assert "rollback" in decided["detail"]
    assert "50 %" not in steps[1]["detail"] and "z-score 25.0" in steps[1]["detail"]
    durs = story.durations(steps)
    assert durs[0] is None and durs[1] == "+2 min 6 s" and durs[3] == "same moment"


def test_timeline_waits_for_the_operator():
    steps = story.timeline(incident(), audit_events()[:1])
    assert steps[0]["key"] == "detected"  # no experiment: starts at the detection
    waiting = next(s for s in steps if s["key"] == "decided")
    assert not waiting["done"] and waiting["label"] == "Waiting for an operator"
    assert not steps[-1]["done"]


def test_matching_experiment():
    assert story.matching_experiment(incident(), [EXPERIMENT]) is EXPERIMENT
    assert story.matching_experiment(incident(service="checkout"), [EXPERIMENT]) is EXPERIMENT
    assert story.matching_experiment(incident(service="cart"), [EXPERIMENT]) is None
    late = incident(window_end=T + timedelta(hours=1))
    assert story.matching_experiment(late, [EXPERIMENT]) is None


def test_recovery_time():
    after = T + timedelta(seconds=131)
    kpis = [
        {
            "window_start": T + timedelta(seconds=120),
            "window_end": T + timedelta(seconds=150),
            "error_rate": 0.4,
        },
        {
            "window_start": T + timedelta(seconds=150),
            "window_end": T + timedelta(seconds=180),
            "error_rate": 0.3,
        },
        {
            "window_start": T + timedelta(seconds=180),
            "window_end": T + timedelta(seconds=210),
            "error_rate": 0.0,
        },
    ]
    assert story.recovery_time(incident(), kpis, after) == T + timedelta(seconds=210)
    assert story.recovery_time(incident(), kpis[:2], after) is None
    assert story.recovery_time(incident(), kpis, None) is None


def test_split_report_facts_hypotheses_actions():
    parts = story.split_report(incident()["report"])
    assert "Payment fails" in parts["facts"]
    assert "flag on" in parts["hypotheses"]
    assert "Disable it" in parts["actions"]
    assert story.split_report(None) == {"facts": "", "hypotheses": "", "actions": ""}
    plain = story.split_report("[offline fallback report - x]\n\nNo AI analysis.")
    assert "No AI analysis" in parts["facts"] or "No AI analysis" in plain["facts"]


def test_evidence_names_its_database():
    ev = {
        "kpi_history": [{"t": "21:53:00", "err_rate": 0.0}, {"t": "21:53:30", "err_rate": 0.5}],
        "error_spans": [{"name": "Charge", "msg": "Invalid token", "ms": 3.0}],
        "slowest_spans": {"error": "timeout"},
        "top_error_logs": [{"message": "payment failed", "count": 12}],
        "recent_logs": [],
        "neighbours": {"callers": [{"service": "checkout"}], "callees": []},
        "upstream_impact": [{"service": "checkout"}, {"service": "frontend"}],
        "dependencies": [],
    }
    items = story.evidence_items(incident(), ev)
    dbs = {i["db"] for i in items}
    assert dbs == {"mongodb", "redis", "neo4j", "elasticsearch"}
    text = {i["title"]: i["text"] for i in items}
    assert "highest error rate 50%" in text["KPI history (last 30 min)"]
    assert "Invalid token" in text["Failed requests (traces)"]
    assert text["Slowest requests (traces)"] == "source unavailable"
    assert "12×" in text["Most frequent error logs"]
    assert text["Recent warnings and errors"] == "nothing found"
    assert "called by checkout" in text["Direct neighbours"]
    assert story.badge("neo4j") == ":blue-badge[Neo4j]"


def test_plain_summary_and_trust_sentence():
    s = view.incident_summary(incident(), now=T + timedelta(minutes=5))
    assert "**error rate** of **payment** rose to **50%** (normally 0%)" in s
    assert "a fix is proposed" in s
    trust = {"score": 96, "level": "high", "notes": ["no logs in the window"]}
    line = view.trust_sentence(incident(trust=trust))
    assert "96/100" in line and "can be relied on" in line and "no logs" in line
    assert view.trust_sentence(incident()) is None


def test_service_health():
    now = T + timedelta(minutes=2)
    kpi = {"service": "payment", "window_end": T, "error_rate": 0.0}
    assert view.service_health(kpi, [], now) == "healthy"
    assert view.service_health(kpi | {"error_rate": 0.2}, [], now) == "degraded"
    assert view.service_health(kpi, [incident(created_at=T)], now) == "degraded"
    assert view.service_health(kpi, [incident(created_at=T, status="resolved")], now) == "healthy"
    assert view.service_health(kpi, [], now + timedelta(minutes=10)) == "down"
    assert view.service_health(None, [], now) == "idle"
    assert view.health_word("down") == "🔴 Down" and view.health_word("x") == "⚪ Unknown"


def test_stage_state_and_words():
    assert view.stage_state(10) == "ok"
    assert view.stage_state(200) == "late"
    assert view.stage_state(400) == "down" and view.stage_state(None) == "down"
    assert view.age_words(30) == "30 s ago" and view.age_words(None) == "never"
    assert view.count_words(1_250_000, "documents") == "1.2 M documents"
    assert view.count_words(43, "keys") == "43 keys"


def test_pipeline_from_signals():
    now = T
    signals = {
        "heartbeats": {
            c: {"time": now.timestamp() - 20, "messages": 100}
            for c in ("metrics-consumer", "traces-consumer", "logs-consumer")
        },
        "newest_kpi": now - timedelta(seconds=40),
        "services": 17,
        "newest_span": now - timedelta(seconds=3),
        "spans_per_min": 6000,
        "mongo_docs": 1_200_000,
        "redis_keys": 43,
        "newest_redis_kpi": now - timedelta(seconds=40),
        "neo4j_nodes": 20,
        "newest_edge": now - timedelta(seconds=8),
        "es_logs": 1_400_000,
        "newest_log": None,  # Elasticsearch unreachable
        "watched": 19,
        "open_unanalysed": [now - timedelta(minutes=8)],
        "pending_actions": 1,
    }
    stages = {s["key"]: s for s in pipeline.from_signals(signals, now)}
    assert [k for k, _ in pipeline.STAGES] == list(stages)
    assert stages["consumers"]["state"] == "ok" and stages["consumers"]["number"] == "3/3"
    assert stages["kafka"]["number"] == 300
    assert stages["elasticsearch"]["state"] == "down"
    assert stages["analyzer"]["state"] == "late" and stages["analyzer"]["number"] == 1
    signals["heartbeats"].pop("logs-consumer")
    stages = {s["key"]: s for s in pipeline.from_signals(signals, now)}
    assert stages["consumers"]["state"] == "late" and stages["consumers"]["number"] == "2/3"


def test_pipeline_accepts_nours_status_shape():
    rows = pipeline._normalise(
        [
            {"stage": "Kafka", "status": "up", "count": 5, "unit": "topics", "age_s": 3},
            {"name": "redis", "status": "stale", "value": 40},
            {"stage": "unknown-thing", "status": "up"},
        ]
    )
    assert [(r["key"], r["state"]) for r in rows] == [("kafka", "ok"), ("redis", "late")]
    assert pipeline._normalise("nonsense") is None


def test_redact_hides_addresses_and_credentials():
    msg = "MongoDB: cannot reach mongodb://sentinel:pw@100.66.1.2:27017 (timeout)"
    out = view.redact(msg)
    assert "100.66" not in out and "pw" not in out and "sentinel:" not in out
    assert out == "MongoDB: cannot reach mongodb://***@<address> (timeout)"
