import mongomock
import pytest

from storage import mongodb


@pytest.fixture
def db(monkeypatch):
    fake = mongomock.MongoClient(tz_aware=True)["sentinel"]
    monkeypatch.setattr(mongodb, "get_db", lambda: fake)
    return fake


def actions(*statuses, mode="operator"):
    return [{"kind": f"k{i}", "mode": mode, "status": s} for i, s in enumerate(statuses)]


def stored(db, inc_id):
    return mongodb.get_incident(inc_id)["actions"]


def test_ids_are_assigned_on_insert_and_update_and_kept(db):
    inc = mongodb.insert_incident({"service": "cart", "actions": actions("proposed", "done")})
    first = stored(db, inc)
    assert all(len(a["id"]) == 12 for a in first) and first[0]["id"] != first[1]["id"]
    mongodb.update_incident(inc, {"actions": [*first, {"kind": "new", "status": "proposed"}]})
    again = stored(db, inc)
    assert [a["id"] for a in again[:2]] == [a["id"] for a in first] and again[2]["id"]


def test_decide_once_then_refuse(db):
    inc = mongodb.insert_incident({"service": "cart", "actions": actions("proposed", "proposed")})
    a0, a1 = (a["id"] for a in stored(db, inc))
    assert mongodb.decide_action(inc, a0, "approved", actor="nour") is True
    assert mongodb.decide_action(inc, a0, "rejected", actor="yesmine") is False  # already decided
    acts = stored(db, inc)
    assert acts[0]["status"] == "approved" and acts[0]["decided_by"] == "nour"
    assert acts[1]["status"] == "proposed"  # the other action is untouched
    trail = mongodb.list_audit(10, target=inc)
    assert trail[0]["action"] == "action.transition" and trail[0]["actor"] == "nour"
    assert trail[0]["details"] == {"action_id": a0, "from": "proposed", "to": "approved"}


def test_unknown_ids_and_bad_transitions(db):
    inc = mongodb.insert_incident({"service": "cart", "actions": actions("proposed")})
    aid = stored(db, inc)[0]["id"]
    assert mongodb.decide_action(inc, "no-such-action", "approved", "op") is False
    assert mongodb.decide_action("0" * 24, aid, "approved", "op") is False
    with pytest.raises(ValueError):
        mongodb.decide_action(inc, aid, "done", "op")
    with pytest.raises(ValueError):
        mongodb.transition_action(inc, aid, "proposed", "executing")
    with pytest.raises(ValueError):
        mongodb.transition_action(inc, aid, "done", "proposed")


def test_claim_execute_finish(db):
    inc = mongodb.insert_incident({"service": "cart", "actions": actions("proposed", "approved")})
    claimed = mongodb.claim_approved_action()
    assert claimed is not None
    incident, action = claimed
    assert incident["id"] == inc and action["kind"] == "k1" and action["status"] == "executing"
    assert mongodb.claim_approved_action() is None  # nothing else approved
    assert mongodb.finish_action(inc, action["id"], "done", result="flag disabled") is True
    assert mongodb.finish_action(inc, action["id"], "failed") is False  # already finished
    final = stored(db, inc)[1]
    assert final["status"] == "done" and final["result"] == "flag disabled"
    assert stored(db, inc)[0]["status"] == "proposed"


def test_claim_ignores_proposed_and_rejected(db):
    mongodb.insert_incident({"service": "cart", "actions": actions("proposed", "rejected", "done")})
    assert mongodb.claim_approved_action() is None


def test_claim_can_be_restricted_to_one_incident(db):
    other = mongodb.insert_incident({"service": "a", "actions": actions("approved")})
    mine = mongodb.insert_incident({"service": "b", "actions": actions("approved")})
    incident, _ = mongodb.claim_approved_action(incident_id=mine)
    assert incident["id"] == mine
    assert stored(db, other)[0]["status"] == "approved"  # untouched


def test_claim_skips_an_action_taken_by_another_worker(db, monkeypatch):
    inc = mongodb.insert_incident({"service": "cart", "actions": actions("approved", "approved")})
    first_id = stored(db, inc)[0]["id"]
    real = mongodb.transition_action

    def racing(incident_id, action_id, *args, **kwargs):
        if action_id == first_id and stored(db, inc)[0]["status"] == "approved":
            real(incident_id, action_id, "approved", "executing", "other-worker")  # lost race
        return real(incident_id, action_id, *args, **kwargs)

    monkeypatch.setattr(mongodb, "transition_action", racing)
    _, action = mongodb.claim_approved_action("me")
    assert action["kind"] == "k1"  # the second one, the first was taken by the other worker


def test_decision_survives_an_unrelated_action_update(db):
    """The race of whole-list writes is gone when both writers use per-action updates."""
    inc = mongodb.insert_incident({"service": "cart", "actions": actions("approved", "proposed")})
    _, running = mongodb.claim_approved_action()  # analyzer takes action 0
    proposed = stored(db, inc)[1]["id"]
    assert mongodb.decide_action(inc, proposed, "approved", "op")  # operator decides action 1
    assert mongodb.finish_action(inc, running["id"], "done", "ok")  # analyzer finishes action 0
    assert [a["status"] for a in stored(db, inc)] == ["done", "approved"]


def test_backfill_gives_ids_to_old_incidents(db):
    old = db.incidents.insert_one({"service": "x", "actions": actions("proposed", "done")})
    assert mongodb.backfill_action_ids() == 1
    assert all(a.get("id") for a in db.incidents.find_one({"_id": old.inserted_id})["actions"])
    assert mongodb.backfill_action_ids() == 0
