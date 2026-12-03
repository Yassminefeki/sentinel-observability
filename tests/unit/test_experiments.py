import json
from datetime import UTC, datetime, timedelta

import pytest

from analysis.flags import FlagStore
from experiments import evaluation, scenarios
from experiments.evaluation import evaluate_run, mentions_culprit, to_markdown

T0 = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def at(seconds):
    return T0 + timedelta(seconds=seconds)


SC_PAY = scenarios.asdict(scenarios.get("payment-failure")) | {"on_at": at(120), "off_at": at(360)}
SC_AD = scenarios.asdict(scenarios.get("ad-failure")) | {"on_at": at(660), "off_at": at(900)}
RUN = {"_id": "run-x", "started_at": T0, "status": "finished",
       "params": {"fault_s": 240, "cooldown_s": 300, "baseline_s": 120},
       "scenarios": [SC_PAY, SC_AD]}

REPORT_OK = "# Report\n## Probable root cause\nThe payment service rejects every token.\n## Impact"
REPORT_WRONG = "# Report\n## Probable root cause\nThe frontend is overloaded.\n"


def incident(i, service, seconds, report=None, flags=()):
    acts = [{"kind": "disable_feature_flags", "params": {"flags": list(flags)}}] if flags else []
    return {"id": i, "service": service, "metric": "error_rate", "created_at": at(seconds),
            "report": report, "actions": acts, "detection_method": "low_volume"}


def test_scoring_of_a_run():
    incidents = [
        incident("a", "checkout", 250, REPORT_OK, ["paymentFailure"]),
        incident("b", "payment", 280, REPORT_OK),
        incident("c", "cart", 300),             # wrong service during payment: false alarm
        incident("d", "frontend", 1500),        # after every window: false alarm
    ]
    res = evaluate_run(RUN, incidents)
    pay, ad = res.scenarios
    assert pay.detected and pay.delay_s == 130 and pay.first_service == "checkout"
    assert pay.root_cause_ok and pay.remediation_ok and pay.detecting_incidents == 2
    assert not ad.detected and ad.delay_s is None
    s = res.summary()
    assert s["recall"] == 0.5 and s["false_alarms"] == 2
    assert s["incident_precision"] == 0.5 and s["median_delay_s"] == 130
    md = to_markdown(res, RUN)
    assert "| payment-failure | `paymentFailure` | yes | 130 s" in md and "**no**" in md


def test_incident_in_grace_period_counts():
    res = evaluate_run(RUN, [incident("a", "ad", 900 + 100)])
    assert res.scenarios[1].detected and res.false_alarms == []


def test_root_cause_match_uses_the_root_cause_section():
    assert mentions_culprit(REPORT_OK, "payment", ("token",))
    assert not mentions_culprit(REPORT_WRONG, "payment", ("token",))
    # "payment" elsewhere in the report does not count
    assert not mentions_culprit("Summary: payment slow\n## Root cause\nfrontend bug\n",
                                "payment", ())
    assert mentions_culprit("## Root Cause\nproduct catalog lock\n", "product-catalog", ())


@pytest.fixture
def flag_file(tmp_path):
    names = {s.flag: s.variant for s in scenarios.SCENARIOS}
    data = {"flags": {f: {"state": "ENABLED", "defaultVariant": "off",
                          "variants": {v: 1, "off": 0}} for f, v in names.items()}}
    path = tmp_path / "f.json"
    path.write_text(json.dumps(data, indent=2) + "\n")
    return path


class FakeRuns:
    def __init__(self):
        self.docs = {}

    def insert_one(self, doc):
        self.docs[doc["_id"]] = doc

    def update_one(self, flt, update):
        doc = self.docs[flt["_id"]]
        for k, v in update.get("$push", {}).items():
            doc[k].append(v)
        doc.update(update.get("$set", {}))


def test_runner_toggles_flags_and_records_timeline(flag_file):
    store, runs = FlagStore(flag_file), FakeRuns()
    seen = []

    def fake_sleep(seconds):
        seen.append((seconds, dict(store.active())))

    chosen = [scenarios.get("payment-failure"), scenarios.get("ad-failure")]
    run_id = scenarios.Runner(store, runs).run(chosen, 240, 300, 120, sleep=fake_sleep)
    assert [s for s, _ in seen] == [120, 240, 300, 240, 300]
    assert seen[1][1] == {"paymentFailure": "100%"} and seen[3][1] == {"adFailure": "on"}
    assert store.active() == {}
    doc = runs.docs[run_id]
    assert doc["status"] == "finished" and [s["name"] for s in doc["scenarios"]] == [
        "payment-failure", "ad-failure"]


def test_runner_restores_flags_when_interrupted(flag_file):
    store, runs = FlagStore(flag_file), FakeRuns()
    calls = []

    def interrupt_during_fault(seconds):
        calls.append(seconds)
        if len(calls) == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        scenarios.Runner(store, runs).run([scenarios.get("payment-failure")], 240, 300, 120,
                                          sleep=interrupt_during_fault)
    assert store.active() == {}
    assert next(iter(runs.docs.values()))["status"] == "interrupted"


def test_runner_refuses_when_a_flag_is_already_on(flag_file):
    store = FlagStore(flag_file)
    store.enable("paymentFailure", "100%")
    with pytest.raises(RuntimeError):
        scenarios.Runner(store, FakeRuns()).run([scenarios.get("payment-failure")], 1, 1, 1,
                                                sleep=lambda s: None)


def test_every_scenario_flag_variant_exists_in_the_demo():
    path = "/flagd/demo.flagd.json"
    try:
        flags = json.load(open(path))["flags"]
    except OSError:
        pytest.skip("demo flag file not mounted")
    for s in scenarios.SCENARIOS:
        assert s.variant in flags[s.flag]["variants"], s.name


def test_precision_recall_edge_cases():
    assert evaluation.precision_recall(0, 0, 0) == (0.0, 0.0)
    assert evaluation.precision_recall(3, 1, 1) == (0.75, 0.75)
