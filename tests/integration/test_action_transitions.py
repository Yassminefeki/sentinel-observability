"""Concurrency of the action life cycle on the real MongoDB (storage/mongodb.py).

  docker compose -f docker-compose.data.yml run --rm --no-deps -v "$PWD:/app" \\
    -e SENTINEL_INTEGRATION=1 --entrypoint python metrics-consumer \\
    -m pytest -q tests/integration/test_action_transitions.py
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("SENTINEL_INTEGRATION") != "1",
    reason="needs the data node (SENTINEL_INTEGRATION=1)",
)


@pytest.fixture
def incident():
    from bson import ObjectId

    from storage import mongodb

    acts = [
        {"kind": "disable_feature_flags", "mode": "operator", "status": "proposed"},
        {"kind": "restart_service", "mode": "operator", "status": "proposed"},
    ]
    inc_id = mongodb.insert_incident(
        {
            "service": "st-concurrency",
            "metric": "error_rate",
            "value": 1.0,
            "zscore": 9.0,
            "status": "action_proposed",
            "actions": acts,
        }
    )
    yield inc_id
    mongodb.get_db()[mongodb.INCIDENTS].delete_one({"_id": ObjectId(inc_id)})
    mongodb.get_db()[mongodb.AUDIT].delete_many({"target": inc_id})


def test_twenty_concurrent_decisions_exactly_one_wins(incident):
    from storage import mongodb

    action_id = mongodb.get_incident(incident)["actions"][0]["id"]
    decisions = ["approved" if i % 2 else "rejected" for i in range(20)]
    with ThreadPoolExecutor(20) as pool:
        wins = list(
            pool.map(lambda d: mongodb.decide_action(incident, action_id, d, f"op-{d}"), decisions)
        )
    assert wins.count(True) == 1
    final = mongodb.get_incident(incident)["actions"]
    assert final[0]["status"] in ("approved", "rejected") and final[1]["status"] == "proposed"
    assert (
        len(
            [
                e
                for e in mongodb.list_audit(50, target=incident)
                if e["action"] == "action.transition"
            ]
        )
        == 1
    )


def test_an_approved_action_is_claimed_once(incident):
    from storage import mongodb

    for a in mongodb.get_incident(incident)["actions"]:
        assert mongodb.decide_action(incident, a["id"], "approved", "op")
    with ThreadPoolExecutor(10) as pool:  # only ever claims from the test incident
        claims = [
            c
            for c in pool.map(
                lambda _: mongodb.claim_approved_action("test", incident_id=incident), range(10)
            )
            if c
        ]
    assert len(claims) == 2  # two approved actions, each claimed by exactly one worker
    assert len({act["id"] for _, act in claims}) == 2
    for inc, act in claims:
        assert act["status"] == "executing"
        assert mongodb.finish_action(inc["id"], act["id"], "done", "test")
