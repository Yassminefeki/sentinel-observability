from datetime import UTC, datetime, timedelta

import pytest

from analysis import actions, evidence_builder, incident_analyzer, trust
from dashboard import view

END = datetime(2026, 12, 3, 16, 0, tzinfo=UTC)


def incident(**kw):
    base = {
        "service": "checkout",
        "metric": "error_rate",
        "value": 0.9,
        "zscore": 7.0,
        "detection_method": "zscore",
        "window_end": END,
        "created_at": END + timedelta(seconds=20),
        "kpi": {"calls": 40},
    }
    return base | kw


def evidence(**kw):
    base = {
        "kpi_history": [{"t": i} for i in range(30)],
        "error_spans": [{"name": "Charge"}],
        "slowest_spans": [],
        "top_error_logs": [{"message": "Invalid token"}],
        "recent_logs": [],
        "neighbours": [{"service": "payment"}],
        "dependencies": [],
        "upstream_impact": [{"service": "frontend"}],
    }
    return base | kw


def test_complete_fresh_evidence_scores_100():
    t = trust.trust_score(incident(), evidence())
    assert t["score"] == 100 and t["level"] == "high" and t["notes"] == []
    assert t["components"] == {"freshness": 25, "observations": 25, "signals": 25, "graph": 25}


def test_stale_detection_loses_freshness():
    late = incident(created_at=END + timedelta(seconds=600))
    assert trust.trust_score(late, evidence())["components"]["freshness"] == 0
    mid = incident(created_at=END + timedelta(seconds=330))
    assert trust.trust_score(mid, evidence())["components"]["freshness"] == 12


def test_few_calls_and_windows_lower_observations():
    t = trust.trust_score(incident(kpi={"calls": 3}), evidence(kpi_history=[{}] * 6))
    # 0.5 * 6/30 + 0.5 * 3/30 = 0.15 -> 4/25
    assert t["components"]["observations"] == 4
    assert "3 calls in the anomalous window" in t["notes"]


def test_low_volume_calls_list_is_summed():
    t = trust.trust_score(incident(kpi={"calls": [10.0, 10.0, 10.0]}), evidence())
    assert t["components"]["observations"] == 25


def test_missing_and_failed_signals():
    empty_logs = evidence(top_error_logs=[], recent_logs=[])
    assert trust.trust_score(incident(), empty_logs)["components"]["signals"] == 21  # 2.5/3
    failed = evidence(
        error_spans={"error": "x"},
        slowest_spans={"error": "x"},
        top_error_logs={"error": "x"},
        recent_logs={"error": "x"},
    )
    t = trust.trust_score(incident(), failed)
    assert t["components"]["signals"] == 8  # metrics only
    assert "traces source unavailable" in t["notes"] and "logs source unavailable" in t["notes"]


def test_graph_coverage():
    assert (
        trust.trust_score(incident(), evidence(neighbours={"error": "down"}))["components"]["graph"]
        == 0
    )
    only_deps = evidence(neighbours=[], dependencies=[{"dependency": "redis"}], upstream_impact=[])
    assert trust.trust_score(incident(), only_deps)["components"]["graph"] == 8


def test_missing_times_do_not_crash():
    t = trust.trust_score({"service": "x"}, {})
    assert 0 <= t["score"] <= 100 and t["level"] == "low"


@pytest.mark.parametrize(
    ("inc", "expected"),
    [
        (incident(zscore=7.0), "high"),
        (incident(zscore=-6.5), "high"),
        (incident(zscore=4.5), "medium"),
        (incident(zscore=3.1), "low"),
        (incident(detection_method="low_volume", value=1.0), "high"),
        (incident(detection_method="low_volume", value=0.6), "medium"),
        (incident(detection_method="low_volume_latency"), "medium"),
    ],
)
def test_detection_confidence(inc, expected):
    assert trust.detection_confidence(inc) == expected


def test_auto_rollback_needs_both_high():
    high = trust.trust_score(incident(), evidence())
    assert trust.allows_auto_rollback(incident(), high)
    assert not trust.allows_auto_rollback(incident(zscore=4.5), high)
    low = trust.trust_score(incident(kpi={"calls": 1}), evidence(kpi_history=[]))
    assert not trust.allows_auto_rollback(incident(), low)
    assert not trust.allows_auto_rollback(incident(), None)


def _modes(props):
    return {a.kind: a.mode for a in props}


def test_auto_rollback_needs_enough_calls():
    # Review of #19: payment at 1-2 calls per window, z = 6.7. Trust stays high (it only
    # loses observation points), confidence is high from z alone: still not automatic.
    sparse = incident(service="payment", zscore=6.7, kpi={"calls": 2})
    t = trust.trust_score(sparse, evidence())
    assert t["level"] == "high" and trust.detection_confidence(sparse) == "high"
    assert not trust.allows_auto_rollback(sparse, t)
    at_floor = incident(zscore=6.7, kpi={"calls": trust.AUTO_ROLLBACK_MIN_CALLS})
    assert trust.allows_auto_rollback(at_floor, trust.trust_score(at_floor, evidence()))
    # low-volume rules: calls summed over the confirmed windows
    lv = incident(detection_method="low_volume", value=1.0, kpi={"calls": [2, 2, 2, 2, 2]})
    assert trust.observed_calls(lv) == 10
    assert trust.allows_auto_rollback(lv, trust.trust_score(lv, evidence()))
    lv_sparse = incident(detection_method="low_volume", value=1.0, kpi={"calls": [1, 0, 2, 1]})
    assert not trust.allows_auto_rollback(lv_sparse, trust.trust_score(lv_sparse, evidence()))


def test_rollback_is_operator_unless_auto_rollback():
    flags = {"paymentFailure": "100%"}
    assert _modes(actions.propose_actions(incident(), "", flags))["disable_feature_flags"] == (
        actions.ApprovalMode.OPERATOR
    )
    auto = actions.propose_actions(incident(), "", flags, auto_rollback=True)
    assert _modes(auto)["disable_feature_flags"] == actions.ApprovalMode.AUTOMATIC
    # only the rollback becomes automatic; restarts stay with the operator
    assert _modes(auto)["restart_service"] == actions.ApprovalMode.OPERATOR
    # no active flag: nothing to roll back, and no crash
    assert "disable_feature_flags" not in _modes(
        actions.propose_actions(incident(), "", {}, auto_rollback=True)
    )


def test_prompt_carries_the_trust_score():
    ev = evidence(incident={"service": "checkout", "metric": "error_rate"})
    ev["trust"] = trust.trust_score(incident(), evidence(recent_logs=[], top_error_logs=[]))
    prompt = evidence_builder.evidence_to_prompt(ev)
    assert "Observability trust score of this evidence: 96/100 (high)" in prompt
    assert "no logs in the window" in prompt


class FakeFlags:
    path = "/flagd/demo.flagd.json"

    def __init__(self):
        self.disabled = []

    def available(self):
        return True

    def active_for(self, service):
        return {"paymentFailure": "100%"}

    def disable(self, names):
        self.disabled += names
        return {n: "100%" for n in names}


class FakeRedis:
    def pipeline(self):
        return self

    def __getattr__(self, name):
        return lambda *a, **k: self


@pytest.mark.parametrize(("setting", "ran"), [("false", False), ("true", True)])
def test_analyzer_stores_trust_and_respects_the_setting(monkeypatch, setting, ran):
    monkeypatch.setenv("AUTO_ROLLBACK", setting)
    monkeypatch.setattr(
        incident_analyzer.evidence_builder,
        "build_evidence",
        lambda inc: evidence(incident={"service": "checkout"}),
    )
    monkeypatch.setattr(incident_analyzer.llm_client, "generate", lambda prompt: "report")
    flags = FakeFlags()
    fields = incident_analyzer.analyze(incident(), actions.Executor(FakeRedis(), flags))
    assert fields["trust"]["score"] == 100 and fields["detection_confidence"] == "high"
    rollback = next(a for a in fields["actions"] if a["kind"] == "disable_feature_flags")
    assert (rollback["status"] == "done") is ran
    assert flags.disabled == (["paymentFailure"] if ran else [])


def test_dashboard_trust_line():
    assert view.trust_line({}) is None
    line = view.trust_line(
        {
            "trust": trust.trust_score(incident(), evidence(recent_logs=[], top_error_logs=[])),
            "detection_confidence": "high",
        }
    )
    assert line.startswith("🟢 Observability trust **96/100** (high)")
    assert "detection confidence **high**" in line and "_no logs in the window_" in line
