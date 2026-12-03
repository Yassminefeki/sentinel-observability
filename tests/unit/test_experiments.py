import json
from datetime import UTC, datetime, timedelta

import pytest

from experiments import evaluation, scenarios

T0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)

FLAGS = {
    "$schema": "https://flagd.dev/schema/v0/flags.json",
    "flags": {
        "paymentFailure": {
            "state": "ENABLED",
            "variants": {"100%": 1, "50%": 0.5, "off": 0},
            "defaultVariant": "off",
        },
        "adHighCpu": {
            "state": "ENABLED",
            "variants": {"on": True, "off": False},
            "defaultVariant": "on",
        },
    },
}


@pytest.fixture
def flag_file(tmp_path):
    p = tmp_path / "demo.flagd.json"
    p.write_text(json.dumps(FLAGS))
    return scenarios.FlagFile(p)


def test_every_scenario_is_well_formed():
    names = [s.name for s in scenarios.SCENARIOS]
    assert len(names) == len(set(names))
    for s in scenarios.SCENARIOS:
        if s.flag:
            assert s.variant and s.target_service and s.expected_metrics


def test_set_variant_keeps_inode_and_returns_previous(flag_file):
    inode = flag_file.path.stat().st_ino
    assert flag_file.set_variant("paymentFailure", "50%") == "off"
    assert flag_file.get_variant("paymentFailure") == "50%"
    assert flag_file.path.stat().st_ino == inode  # flagd's watcher keeps working
    with pytest.raises(KeyError):
        flag_file.set_variant("paymentFailure", "75%")
    with pytest.raises(KeyError):
        flag_file.set_variant("noSuchFlag", "on")


def test_reset_all(flag_file):
    assert flag_file.reset_all() == ["adHighCpu"]
    assert flag_file.get_variant("adHighCpu") == "off"


class FakeStore:
    def __init__(self):
        self.docs = {}

    def insert_experiment(self, doc):
        self.docs["1"] = doc
        return "1"

    def update_experiment(self, exp_id, fields):
        self.docs[exp_id].update(fields)


def test_run_switches_flag_records_and_restores(flag_file, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        scenarios,
        "_countdown",
        lambda s: seen.setdefault("during", flag_file.get_variant("paymentFailure")),
    )
    store = FakeStore()
    doc = scenarios.run(scenarios.get("payment-failure"), flag_file, duration_s=1, store=store)
    assert seen["during"] == "50%"
    assert flag_file.get_variant("paymentFailure") == "off"  # restored
    assert doc["status"] == "done" and store.docs["1"]["status"] == "done"
    assert store.docs["1"]["end"] >= store.docs["1"]["start"]


def test_run_restores_on_interrupt(flag_file, monkeypatch):
    def boom(_s):
        raise KeyboardInterrupt

    monkeypatch.setattr(scenarios, "_countdown", boom)
    store = FakeStore()
    with pytest.raises(KeyboardInterrupt):
        scenarios.run(scenarios.get("payment-failure"), flag_file, store=store)
    assert flag_file.get_variant("paymentFailure") == "off"
    assert store.docs["1"]["status"] == "interrupted"


def _exp(name, target, start_min, dur_min=5, also=()):
    return {
        "scenario": name,
        "flag": "f",
        "target_service": target,
        "also_affected": list(also),
        "expected_metrics": ["error_rate"],
        "start": T0 + timedelta(minutes=start_min),
        "end": T0 + timedelta(minutes=start_min + dur_min),
    }


def _inc(service, minute, metric="error_rate"):
    return {
        "service": service,
        "metric": metric,
        "value": 0.5,
        "zscore": 9,
        "created_at": T0 + timedelta(minutes=minute),
    }


def test_evaluation_counts_and_delays():
    experiments = [
        _exp("payment-failure", "payment", 0, also=("checkout",)),
        _exp("ad-failure", "ad", 20),
        {"scenario": "baseline", "flag": None, "start": T0 + timedelta(minutes=40)},
    ]
    incidents = [
        _inc("checkout", 1.5),  # victim detected first
        _inc("payment", 2),  # target, expected metric
        _inc("payment", 6),  # inside grace (end at 5 min + 2 min)
        _inc("cart", 3),  # unrelated service during a fault: ignored
        _inc("frontend", 45, "p95_ms"),  # false positive during the baseline
    ]
    r = evaluation.evaluate(experiments, incidents, T0, T0 + timedelta(hours=1), grace_s=120)
    pay, ad = r.experiments
    assert pay.detected and pay.first_service == "checkout" and not pay.exact_target
    assert pay.time_to_detect_s == 90 and pay.expected_metric_hit and pay.matching_incidents == 3
    assert not ad.detected
    assert (r.true_positives, r.false_positives, r.detected, r.false_negatives) == (3, 1, 1, 1)
    assert r.precision == pytest.approx(0.75) and r.recall == pytest.approx(0.5)
    md = evaluation.to_markdown(r)
    assert "| ad-failure | ad | **no** |" in md and "recall 50%" in md


def test_evaluation_writes_outputs(tmp_path):
    r = evaluation.evaluate([_exp("x", "a", 0)], [_inc("a", 1)], T0, T0 + timedelta(hours=1))
    paths = evaluation.write_outputs(r, tmp_path)
    assert all(p.exists() for p in paths)


REPORT_OK = (
    "# Report\n## Probable root cause\nThe payment service rejects every token.\n## Impact\n"
)
REPORT_WRONG = "# Summary\npayment errors\n## Probable root cause\nThe frontend is overloaded.\n"


def test_evaluation_judges_root_cause_and_remediation():
    rollback = [{"kind": "disable_feature_flags", "params": {"flags": ["f"]}}]
    experiments = [
        _exp("payment-failure", "payment", 0, also=("checkout",)),
        _exp("ad-failure", "ad", 20),
    ]
    incidents = [
        _inc("checkout", 1) | {"report": REPORT_WRONG},
        _inc("payment", 2) | {"report": REPORT_OK, "actions": rollback},
        _inc("ad", 21) | {"report": "## Root cause\nthe ad service", "offline_report": True},
    ]
    r = evaluation.evaluate(experiments, incidents, T0, T0 + timedelta(hours=1))
    pay, ad = r.experiments
    assert pay.root_cause_named and pay.remediation_proposed
    assert not ad.root_cause_named  # the offline fallback does not count as an analysis
    assert not ad.remediation_proposed
    assert r.root_cause_rate == pytest.approx(0.5) and r.remediation_rate == pytest.approx(0.5)
    md = evaluation.to_markdown(r)
    assert "| yes | yes |" in md and "root cause named by the LLM report in **50%**" in md


def test_root_cause_section_is_what_counts():
    assert evaluation.names_service(REPORT_OK, "payment")
    assert not evaluation.names_service(REPORT_WRONG, "payment")  # only in the summary
    assert evaluation.names_service("## Root Cause\nproduct catalog lock", "product-catalog")
    assert not evaluation.names_service(None, "payment")


def test_rates_are_empty_without_detections():
    r = evaluation.evaluate([_exp("x", "a", 0)], [], T0, T0 + timedelta(hours=1))
    assert r.root_cause_rate is None and r.remediation_rate is None
    assert "**-**" in evaluation.to_markdown(r)


# ------------------------------------------------------------ frozen specification
def test_docs_table_matches_the_code():
    from pathlib import Path

    doc = (Path(__file__).resolve().parents[2] / "docs" / "experiments.md").read_text()
    block = doc.split("<!-- spec:start -->\n")[1].split("<!-- spec:end -->")[0]
    assert block == scenarios.spec_table(), "run `python -m experiments.scenarios spec`"


def test_every_suite_scenario_is_fully_specified():
    suite = scenarios.suite_scenarios()
    assert len(suite) == 9 and "kafka-queue" not in [s.name for s in suite]
    for s in suite:
        assert s.flag in s.expected_remediation and s.flag in s.expected_root_cause
        assert s.duration_s == 300 and s.cooldown_s == 600
        assert s.detected_on[0] == s.target_service
    assert scenarios.get("baseline").duration_s == 3600


def test_suite_resumes_from_a_scenario_and_uses_each_cooldown(monkeypatch, flag_file):
    ran, waited = [], []
    monkeypatch.setattr(scenarios, "run", lambda s, *a, **k: ran.append(s.name))
    monkeypatch.setattr(scenarios, "_countdown", waited.append)
    scenarios.suite(flag_file, None, None, None, start_from="product-catalog-lock")
    names = [s.name for s in scenarios.suite_scenarios()]
    assert ran == names[names.index("product-catalog-lock") :]
    assert waited == [600] * (len(ran) - 1)  # no cooldown after the last one
    with pytest.raises(SystemExit):
        scenarios.suite(flag_file, None, None, None, start_from="kafka-queue")


def test_run_records_the_specification(flag_file, monkeypatch):
    monkeypatch.setattr(scenarios, "_countdown", lambda s: None)
    store = FakeStore()
    scenarios.run(scenarios.get("payment-failure"), flag_file, store=store)
    doc = store.docs["1"]
    assert doc["expected_remediation"] == "disable_feature_flags [paymentFailure]"
    assert doc["in_suite"] is True and doc["cooldown_s"] == 600


def test_runs_outside_the_suite_are_not_scored():
    manual = _exp("kafka-queue", "accounting", 0) | {"in_suite": False}
    r = evaluation.evaluate([manual], [], T0, T0 + timedelta(hours=1))
    assert r.experiments == [] and r.recall == 0.0


# ----------------------------------------------------------------- close / invalid
def test_close_an_open_record_and_exclude_it_from_scoring(monkeypatch):
    import mongomock

    from storage import mongodb

    fake = mongomock.MongoClient(tz_aware=True)["sentinel"]
    monkeypatch.setattr(mongodb, "get_db", lambda: fake)
    exp_id = mongodb.insert_experiment(
        {
            "scenario": "shipping-slowdown",
            "flag": "intlShippingSlowdown",
            "start": T0,
            "duration_s": 300,
            "status": "running",
            "target_service": "shipping",
        }
    )
    assert [r["id"] for r in scenarios.open_experiments(mongodb)] == [exp_id]
    closed = scenarios.close_experiment(mongodb, exp_id, note="data node offline")
    assert closed["end"] == T0 + timedelta(seconds=300) and closed["status"] == "invalid"
    assert scenarios.open_experiments(mongodb) == []
    with pytest.raises(SystemExit):  # never overwrite a real end
        scenarios.close_experiment(mongodb, exp_id)
    rec = mongodb.list_experiments()[0]
    r = evaluation.evaluate([rec], [_inc("shipping", 1)], T0, T0 + timedelta(hours=1))
    assert r.experiments == []  # invalid runs are not scored


def test_failed_final_write_still_restores_the_flag(flag_file, monkeypatch, capsys):
    class BrokenStore(FakeStore):
        def update_experiment(self, exp_id, fields):
            raise ConnectionError("data node offline")

    monkeypatch.setattr(scenarios, "_countdown", lambda s: None)
    scenarios.run(scenarios.get("payment-failure"), flag_file, store=BrokenStore())
    assert flag_file.get_variant("paymentFailure") == "off"
    assert "experiments.scenarios close 1 --status done" in capsys.readouterr().err


def test_close_rejects_a_malformed_id(monkeypatch):
    from storage import mongodb

    with pytest.raises(SystemExit, match="not an experiment id"):
        scenarios.close_experiment(mongodb, "6b11a2xxxxxxxxxxxxxxxxxx")


def test_open_records_include_an_explicit_null_end(monkeypatch):
    import mongomock

    from storage import mongodb

    fake = mongomock.MongoClient(tz_aware=True)["sentinel"]
    monkeypatch.setattr(mongodb, "get_db", lambda: fake)
    null_end = mongodb.insert_experiment({"scenario": "a", "flag": "f", "start": T0, "end": None})
    mongodb.insert_experiment({"scenario": "b", "flag": "f", "start": T0, "end": T0})
    assert [r["id"] for r in scenarios.open_experiments(mongodb)] == [null_end]
