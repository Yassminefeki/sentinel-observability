import json

import pytest

from analysis import actions, incident_analyzer
from analysis.actions import Executor, propose_actions
from analysis.flags import FlagStore

FLAGS = {
    "flags": {
        "paymentFailure": {"state": "ENABLED", "defaultVariant": "100%",
                           "variants": {"100%": 1, "off": 0}},
        "paymentUnreachable": {"state": "ENABLED", "defaultVariant": "off",
                               "variants": {"on": True, "off": False}},
        "adFailure": {"state": "ENABLED", "defaultVariant": "on",
                      "variants": {"on": True, "off": False}},
    }
}
INCIDENT = {"id": "i1", "service": "payment", "metric": "error_rate", "value": 0.8}


@pytest.fixture
def flag_file(tmp_path):
    path = tmp_path / "demo.flagd.json"
    path.write_text(json.dumps(FLAGS, indent=2) + "\n")
    return path


class FakePipe:
    def __init__(self, store):
        self.store = store

    def lpush(self, key, value):
        self.store.setdefault(key, []).insert(0, value)

    def ltrim(self, key, start, end):
        self.store[key] = self.store[key][start:end + 1]

    def expire(self, key, ttl):
        self.store["ttl:" + key] = ttl

    def publish(self, channel, message):
        self.store.setdefault("published", []).append(message)

    def execute(self):
        return []


class FakeRedis:
    def __init__(self):
        self.store = {}

    def pipeline(self):
        return FakePipe(self.store)

    def lrange(self, key, start, end):
        return self.store.get(key, [])[start:end + 1]


def test_flag_store_lists_and_disables_related_flags(flag_file):
    store = FlagStore(flag_file)
    assert store.active() == {"paymentFailure": "100%", "adFailure": "on"}
    assert store.active_for("payment") == {"paymentFailure": "100%"}
    assert store.disable(["paymentFailure"]) == {"paymentFailure": "100%"}
    assert store.active_for("payment") == {}
    assert store.disable(["paymentFailure"]) == {}  # already off: no write


def test_flag_store_rejects_unknown_flag(flag_file):
    with pytest.raises(KeyError):
        FlagStore(flag_file).disable(["nope"])


def test_disable_flags_is_proposed_only_when_a_related_flag_is_on():
    kinds = [a.kind for a in propose_actions(INCIDENT, active_flags={"paymentFailure": "100%"})]
    assert "disable_feature_flags" in kinds and "check_recent_changes" not in kinds
    kinds = [a.kind for a in propose_actions(INCIDENT)]
    assert "disable_feature_flags" not in kinds and "check_recent_changes" in kinds


def test_automatic_actions_run_and_operator_actions_wait(flag_file):
    redis = FakeRedis()
    ex = Executor(redis, FlagStore(flag_file))
    proposed = propose_actions(INCIDENT, active_flags={"paymentFailure": "100%"})
    done = {a["kind"]: a for a in (ex.run(p.to_dict(), INCIDENT) for p in proposed)}
    assert done["notify"]["status"] == "done"
    assert done["annotate"]["status"] == "done"
    assert done["disable_feature_flags"]["status"] == "proposed"  # needs approval
    assert FlagStore(flag_file).active_for("payment") == {"paymentFailure": "100%"}
    note = actions.recent_notifications(redis)[0]
    assert note["service"] == "payment" and note["incident_id"] == "i1"
    assert redis.store["ttl:" + actions.NOTIFICATIONS_KEY] == actions.NOTIFICATIONS_TTL_S


def test_approved_flag_action_switches_the_flag_off(flag_file):
    ex = Executor(FakeRedis(), FlagStore(flag_file))
    action = {"kind": "disable_feature_flags", "target": "payment", "mode": "operator",
              "status": "approved", "params": {"flags": ["paymentFailure"]}}
    out = ex.run(action, INCIDENT)
    assert out["status"] == "done" and "paymentFailure (was 100%)" in out["result"]
    assert FlagStore(flag_file).active() == {"adFailure": "on"}


def test_approved_manual_and_failing_actions(tmp_path):
    ex = Executor(FakeRedis(), FlagStore(tmp_path / "missing.json"))
    manual = ex.run({"kind": "restart_service", "mode": "operator", "status": "approved"}, {})
    assert manual["status"] == "manual"
    failed = ex.run({"kind": "disable_feature_flags", "mode": "operator", "status": "approved",
                     "params": {"flags": ["paymentFailure"]}}, {})
    assert failed["status"] == "failed" and "FileNotFoundError" in failed["result"]
    rejected = {"kind": "restart_service", "mode": "operator", "status": "rejected"}
    assert ex.run(rejected, {}) == rejected


class FakeMongo:
    def __init__(self, incidents):
        self.incidents = incidents
        self.updates = []

    def list_incidents(self, limit, status=None):
        return [i for i in self.incidents if i["status"] == status]

    def update_incident(self, incident_id, fields):
        self.updates.append((incident_id, fields))


def test_execute_approved_runs_only_approved_actions(monkeypatch, flag_file):
    incident = dict(INCIDENT, status="action_proposed", actions=[
        {"kind": "notify", "mode": "automatic", "status": "done", "result": "ok"},
        {"kind": "disable_feature_flags", "mode": "operator", "status": "approved",
         "params": {"flags": ["paymentFailure"]}},
        {"kind": "restart_service", "mode": "operator", "status": "proposed"},
    ])
    fake = FakeMongo([incident])
    monkeypatch.setattr(incident_analyzer, "mongodb", fake)
    ex = Executor(FakeRedis(), FlagStore(flag_file))
    assert incident_analyzer.execute_approved(ex) == 1
    (_, fields), = fake.updates
    statuses = [a["status"] for a in fields["actions"]]
    assert statuses == ["done", "done", "proposed"]
    assert incident_analyzer.execute_approved(ex) == 1  # fake does not persist: runs again
