import threading

import pytest

from dashboard import auth
from storage import mongodb
from tests.unit.fake_mongo import AtomicDatabase

PASSWORD = "correct horse battery staple"


class FakeStore:
    def __init__(self, decide_result=True):
        self.calls = []
        self.decide_result = decide_result

    def decide_action(self, incident_id, action_id, decision, actor):
        self.calls.append(("decide", incident_id, action_id, decision, actor))
        return self.decide_result

    def update_incident(self, incident_id, fields, actor="system"):
        self.calls.append(("update", incident_id, fields, actor))
        return True


ACTION = {
    "id": "a1b2c3d4e5f6",
    "kind": "disable_feature_flags",
    "mode": "operator",
    "status": "proposed",
}


def operator(name="Yesmine"):
    state = auth.AuthState()
    assert auth.login(state, name, PASSWORD, PASSWORD, now=0) == f"Signed in as {name}."
    return state


# --------------------------------------------------------------- viewer is read-only
def test_viewer_cannot_approve_reject_or_resolve():
    viewer, store = auth.AuthState(), FakeStore()
    for decision in ("approved", "rejected"):
        with pytest.raises(PermissionError):
            auth.decide(viewer, store, "inc1", ACTION, decision)
    with pytest.raises(PermissionError):
        auth.resolve(viewer, store, "inc1")
    assert store.calls == []  # nothing reached the database
    assert not auth.can_decide(viewer, ACTION)


def test_login_is_disabled_without_operator_password():
    state = auth.AuthState()
    msg = auth.login(state, "Yesmine", "", "", now=0)
    assert "disabled" in msg and not state.is_operator


def test_wrong_password_and_lockout():
    state = auth.AuthState()
    for _ in range(auth.MAX_FAILURES - 1):
        assert auth.login(state, "x", "wrong", PASSWORD, now=100) == "Wrong password."
    assert "locked" in auth.login(state, "x", "wrong", PASSWORD, now=100)
    # even the right password is refused while locked
    assert "Too many" in auth.login(state, "x", PASSWORD, PASSWORD, now=100 + auth.LOCKOUT_S - 1)
    assert not state.is_operator
    assert auth.login(state, "x", PASSWORD, PASSWORD, now=100 + auth.LOCKOUT_S) == "Signed in as x."


def test_name_is_required_and_cleaned_for_the_audit():
    state = auth.AuthState()
    assert "Enter your name" in auth.login(state, " <>$ ", PASSWORD, PASSWORD, now=0)
    assert auth.clean_name("Nour <script> El-Houda") == "Nour script El-Houda"
    assert len(auth.clean_name("a" * 100)) == 40


def test_logout_returns_to_viewer():
    state = operator()
    auth.logout(state)
    assert not state.is_operator and state.actor == "viewer"


# ------------------------------------------------------------ operator decisions
def test_operator_decision_carries_the_operator_name():
    state, store = operator("Yesmine"), FakeStore()
    assert auth.decide(state, store, "inc1", ACTION, "approved") is True
    assert store.calls == [("decide", "inc1", "a1b2c3d4e5f6", "approved", "operator:Yesmine")]
    auth.resolve(state, store, "inc1")
    assert store.calls[-1] == ("update", "inc1", {"status": "resolved"}, "operator:Yesmine")


def test_buttons_only_for_pending_operator_actions_with_an_id():
    state = operator()
    assert auth.can_decide(state, ACTION)
    assert not auth.can_decide(state, ACTION | {"status": "approved"})
    assert not auth.can_decide(state, ACTION | {"mode": "automatic"})
    assert not auth.can_decide(state, {k: v for k, v in ACTION.items() if k != "id"})
    with pytest.raises(ValueError):
        auth.decide(state, FakeStore(), "inc1", {"mode": "operator"}, "approved")
    with pytest.raises(ValueError):
        auth.decide(state, FakeStore(), "inc1", ACTION, "maybe")


# --------------------------------------- end to end with Nour's storage helper
@pytest.fixture
def db(monkeypatch):
    fake = AtomicDatabase()
    monkeypatch.setattr(mongodb, "get_db", lambda: fake)
    return fake


def test_two_operators_click_at_once_only_one_decision_wins(db):
    inc = mongodb.insert_incident({"service": "payment", "actions": [dict(ACTION, id=None)]})
    act = mongodb.get_incident(inc)["actions"][0]
    nour, yesmine = operator("Nour"), operator("Yesmine")
    results = {}
    barrier = threading.Barrier(2)

    def click(name, state, decision):
        barrier.wait()
        results[name] = auth.decide(state, mongodb, inc, act, decision)

    threads = [
        threading.Thread(target=click, args=("Nour", nour, "approved")),
        threading.Thread(target=click, args=("Yesmine", yesmine, "rejected")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results.values()) == [False, True]
    winner = next(n for n, ok in results.items() if ok)
    stored = mongodb.get_incident(inc)["actions"][0]
    assert stored["status"] == {"Nour": "approved", "Yesmine": "rejected"}[winner]
    assert stored["decided_by"] == f"operator:{winner}"
    trail = [e for e in mongodb.list_audit(10, target=inc) if e["action"] == "action.transition"]
    assert len(trail) == 1 and trail[0]["actor"] == f"operator:{winner}"


def test_resolve_is_audited_with_the_operator(db):
    inc = mongodb.insert_incident({"service": "cart", "actions": []})
    auth.resolve(operator("Nour"), mongodb, inc)
    assert mongodb.get_incident(inc)["status"] == "resolved"
    assert mongodb.list_audit(5, target=inc)[0]["actor"] == "operator:Nour"


# ------------------------------------------------------------------ resolve all
def test_viewer_cannot_resolve_all():
    store = FakeStore()
    with pytest.raises(PermissionError):
        auth.resolve_all(auth.AuthState(), store, [{"id": "i1", "status": "open"}])
    assert store.calls == []


def test_resolve_all_skips_analyzing_and_resolved():
    store = FakeStore()
    rows = [
        {"id": "i1", "status": "open"},
        {"id": "i2", "status": "action_proposed"},
        {"id": "i3", "status": "analyzing"},  # the analyzer owns it
        {"id": "i4", "status": "resolved"},
        {"status": "open"},  # no id: cannot be addressed
    ]
    assert auth.resolve_all(operator(), store, rows) == 2
    assert store.calls == [
        ("update", "i1", {"status": "resolved"}, "operator:Yesmine"),
        ("update", "i2", {"status": "resolved"}, "operator:Yesmine"),
    ]


def test_resolve_all_audits_each_incident(db):
    ids = [mongodb.insert_incident({"service": s, "metric": "p95_ms"}) for s in ("a", "b")]
    rows = mongodb.list_incidents(10)
    assert auth.resolve_all(operator("Nour"), mongodb, rows) == 2
    assert {mongodb.get_incident(i)["status"] for i in ids} == {"resolved"}
    events = mongodb.list_audit(10)
    assert {e["target"] for e in events} == set(ids)
    assert {e["actor"] for e in events} == {"operator:Nour"}
