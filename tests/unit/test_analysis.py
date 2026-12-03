from datetime import UTC, datetime

from analysis import actions, evidence_builder, incident_analyzer

INCIDENT = {
    "id": "abc",
    "service": "checkout",
    "metric": "error_rate",
    "value": 0.4,
    "zscore": 12.5,
    "baseline_mean": 0.01,
    "baseline_sigma": 0.02,
    "window_end": datetime(2026, 12, 3, 10, 30, 30, tzinfo=UTC),
}


def _patch_sources(monkeypatch, fail_neo4j=False):
    m, n, e = evidence_builder.mongodb, evidence_builder.neo4j_store, evidence_builder.elastic
    monkeypatch.setattr(
        m,
        "get_kpi_history",
        lambda *a, **k: [
            {"window_start": "2026-12-03T10:30:00", "calls": 10, "error_rate": 0.4, "p95_ms": 30.0}
        ],
    )
    monkeypatch.setattr(
        m,
        "get_error_spans",
        lambda *a, **k: [
            {
                "name": "PlaceOrder",
                "duration_ms": 12.0,
                "status_code": "ERROR",
                "status_message": "payment failed" * 50,
                "trace_id": "t1",
            }
        ],
    )
    monkeypatch.setattr(m, "get_slowest_spans", lambda *a, **k: [])

    def boom(*a, **k):
        raise ConnectionError("neo4j down")

    neighbours = boom if fail_neo4j else (lambda *a, **k: {"callers": [], "callees": []})
    monkeypatch.setattr(n, "get_neighbours", neighbours)
    monkeypatch.setattr(n, "get_upstream", lambda *a, **k: [{"service": "frontend", "hops": 1}])
    monkeypatch.setattr(n, "get_dependencies", lambda *a, **k: [])
    monkeypatch.setattr(e, "top_error_messages", lambda *a, **k: [{"message": "x", "count": 3}])
    monkeypatch.setattr(
        e,
        "search_logs",
        lambda *a, **k: [
            {"@timestamp": "2026-12-03T10:30:10Z", "level": "ERROR", "body": "card declined"}
        ],
    )


def test_evidence_survives_a_database_failure(monkeypatch):
    _patch_sources(monkeypatch, fail_neo4j=True)
    ev = evidence_builder.build_evidence(INCIDENT)
    assert "error" in ev["neighbours"]
    assert ev["upstream_impact"] == [{"service": "frontend", "hops": 1}]
    assert ev["error_spans"][0]["msg"].startswith("payment failed")
    assert len(ev["error_spans"][0]["msg"]) <= 160


def test_prompt_is_bounded_and_mentions_the_incident(monkeypatch):
    _patch_sources(monkeypatch)
    ev = evidence_builder.build_evidence(INCIDENT)
    ev["recent_logs"] = [{"body": "y" * 500}] * 200  # oversized section
    prompt = evidence_builder.evidence_to_prompt(ev)
    assert "checkout" in prompt and "error_rate" in prompt
    assert len(prompt) <= evidence_builder.MAX_PROMPT_CHARS
    assert "(truncated)" in prompt


def test_actions_depend_on_metric_and_serialise():
    acts = actions.propose_actions(INCIDENT)
    kinds = {a.kind: a.to_dict() for a in acts}
    assert kinds["notify"]["mode"] == "automatic"
    assert kinds["restart_service"]["mode"] == "operator"
    assert kinds["restart_service"]["status"] == "proposed"


class FakeExecutor:
    class flags:  # noqa: N801 - mimics the FlagStore attribute
        @staticmethod
        def available():
            return False

    def run(self, action, incident):
        if action["mode"] == "automatic":
            return {**action, "status": "done", "result": "ok"}
        return action


class FakeMongo:
    def __init__(self, incident):
        self.incident = incident
        self.updates = []

    def claim_open_incident(self):
        inc, self.incident = self.incident, None
        return inc

    def update_incident(self, incident_id, fields):
        self.updates.append((incident_id, fields))
        return True


def test_process_one_stores_report_and_actions(monkeypatch):
    _patch_sources(monkeypatch)
    fake = FakeMongo(dict(INCIDENT))
    monkeypatch.setattr(incident_analyzer, "mongodb", fake)
    monkeypatch.setattr(incident_analyzer.llm_client, "generate", lambda p: "## Summary\nok")
    assert incident_analyzer.process_one(FakeExecutor()) is True
    assert incident_analyzer.process_one(FakeExecutor()) is False
    incident_id, fields = fake.updates[0]
    assert incident_id == "abc" and fields["status"] == "action_proposed"
    assert fields["report"].startswith("## Summary")
    notify = next(a for a in fields["actions"] if a["kind"] == "notify")
    assert notify["status"] == "done"


def test_process_one_retries_then_gives_up(monkeypatch):
    def broken(_):
        raise RuntimeError("evidence exploded")

    monkeypatch.setattr(incident_analyzer.evidence_builder, "build_evidence", broken)
    fake = FakeMongo(dict(INCIDENT))
    monkeypatch.setattr(incident_analyzer, "mongodb", fake)
    incident_analyzer.process_one(FakeExecutor())
    assert fake.updates[-1][1]["status"] == "open"
    fake.incident = dict(INCIDENT, analysis_attempts=2)
    incident_analyzer.process_one(FakeExecutor())
    last = fake.updates[-1][1]
    assert last["status"] == "action_proposed" and "failed" in last["report"]
