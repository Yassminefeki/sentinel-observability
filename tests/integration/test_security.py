"""Permission tests with security on (docs/security.md): each account can do its job and
nothing more. Nothing is written: denied writes are attempted on no-match filters or checked
with Redis ACL DRYRUN / Elasticsearch has_privileges.

Run on the data node once access control is on:
  docker compose -f docker-compose.data.yml run --rm --no-deps -v "$PWD:/app" \\
    -e SENTINEL_SECURITY=1 --entrypoint python metrics-consumer \\
    -m pytest -q tests/integration/test_security.py
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("SENTINEL_SECURITY") != "1", reason="needs the data node with security on"
)
MONGO = os.environ.get("TEST_MONGO_HOST", "mongodb:27017")
REDIS_HOST = os.environ.get("TEST_REDIS_HOST", "redis")
ES = os.environ.get("TEST_ES_URL", "http://elasticsearch:9200")
NO_MATCH = {"_id": "permission-test-no-such-document"}


def env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        pytest.fail(f"{name} is empty: is access control switched on in .env?")
    return value


# ---------------------------------------------------------------- MongoDB
def mongo(prefix: str):
    from pymongo import MongoClient

    uri = (
        f"mongodb://{env(prefix + '_USERNAME')}:{env(prefix + '_PASSWORD')}@{MONGO}"
        "/?authSource=admin"
    )
    return MongoClient(uri, serverSelectionTimeoutMS=5000)["sentinel"]


def assert_unauthorized(fn) -> None:
    from pymongo.errors import OperationFailure

    with pytest.raises(OperationFailure) as exc:
        fn()
    assert exc.value.code == 13, exc.value  # Unauthorized


def test_mongo_readonly_reads_but_cannot_write():
    db = mongo("MONGO_READONLY")
    db.service_kpis.find_one()
    db.incidents.find_one()
    assert_unauthorized(lambda: db.incidents.insert_one({"permission_test": True}))
    assert_unauthorized(lambda: db.incidents.update_one(NO_MATCH, {"$set": {"status": "approved"}}))
    assert_unauthorized(lambda: db.spans.delete_one(NO_MATCH))


def test_mongo_app_writes_only_incidents_experiments_audit():
    db = mongo("MONGO_APP")
    db.spans.find_one()
    for coll in ("incidents", "experiments", "audit"):  # allowed (no-match update writes nothing)
        db[coll].update_one(NO_MATCH, {"$set": {"permission_test": True}})
    for coll in ("spans", "service_kpis", "metric_windows"):
        assert_unauthorized(lambda c=coll: db[c].update_one(NO_MATCH, {"$set": {"x": 1}}))
    assert_unauthorized(lambda: db.incidents.delete_one(NO_MATCH))
    assert_unauthorized(lambda: db.spans.drop())


def test_mongo_ingest_cannot_touch_other_databases():
    db = mongo("MONGO_INGEST")
    db.spans.find_one()
    other = db.client["admin"]
    assert_unauthorized(lambda: other.command("usersInfo"))


# ------------------------------------------------------------------ Redis
def redis_admin():
    import redis

    return redis.Redis(host=REDIS_HOST, password=env("REDIS_PASSWORD"), decode_responses=True)


def dryrun(user: str, *cmd: str) -> bool:
    """True if Redis would allow `user` to run `cmd` (nothing is executed)."""
    return redis_admin().execute_command("ACL", "DRYRUN", user, *cmd) == "OK"


def test_redis_app_user():
    import redis

    user = env("REDIS_APP_USERNAME")
    app = redis.Redis(host=REDIS_HOST, username=user, password=env("REDIS_APP_PASSWORD"))
    assert app.ping()
    for cmd in (
        ["LRANGE", "sentinel:kpi:series:cart", "0", "9"],
        ["HGETALL", "sentinel:kpi:latest:cart"],
        ["SET", "incident:dedup:cart:p95_ms", "1", "NX", "EX", "300"],
        ["LPUSH", "sentinel:notifications", "x"],
        ["LTRIM", "sentinel:notifications", "0", "199"],
        ["LLEN", "sentinel:notifications"],
        ["PUBLISH", "sentinel:notifications", "x"],
    ):
        assert dryrun(user, *cmd), f"should be allowed: {cmd}"
    for cmd in (
        ["DEL", "sentinel:kpi:series:cart"],
        ["HSET", "sentinel:kpi:latest:cart", "a", "1"],
        ["LPUSH", "sentinel:kpi:series:cart", "x"],
        ["SET", "other", "1"],
        ["FLUSHALL"],
        ["CONFIG", "GET", "*"],
        ["KEYS", "*"],
        ["ACL", "LIST"],
        ["SHUTDOWN"],
    ):
        assert not dryrun(user, *cmd), f"should be denied: {cmd}"


def test_redis_ingest_user():
    user = env("REDIS_INGEST_USERNAME")
    for cmd in (
        ["LPUSH", "sentinel:kpi:series:cart", "x"],
        ["HSET", "sentinel:kpi:latest:cart", "a", "1"],
        ["PUBLISH", "sentinel:kpi", "x"],
        ["SET", "sentinel:heartbeat:x", "1", "EX", "120"],
    ):
        assert dryrun(user, *cmd), f"should be allowed: {cmd}"
    for cmd in (
        ["SET", "incident:dedup:x", "1"],
        ["SET", "other", "1"],
        ["FLUSHALL"],
        ["CONFIG", "GET", "*"],
        ["KEYS", "*"],
    ):
        assert not dryrun(user, *cmd), f"should be denied: {cmd}"


def test_redis_rejects_bad_password():
    import redis

    with pytest.raises(redis.exceptions.AuthenticationError):
        redis.Redis(host=REDIS_HOST, username=env("REDIS_APP_USERNAME"), password="wrong").ping()


# ---------------------------------------------------------- Elasticsearch
def es(prefix: str):
    from elasticsearch import Elasticsearch

    return Elasticsearch(ES, basic_auth=(env(prefix + "_USERNAME"), env(prefix + "_PASSWORD")))


def test_es_requires_authentication():
    from elasticsearch import Elasticsearch
    from elasticsearch.exceptions import AuthenticationException

    with pytest.raises(AuthenticationException):
        Elasticsearch(ES).cluster.health()


def test_es_reader_can_search_but_not_write():
    from elasticsearch.exceptions import AuthorizationException

    app = es("ES_APP")
    app.search(index="sentinel-logs-*", size=1, ignore_unavailable=True)
    p = app.security.has_privileges(
        index=[{"names": ["sentinel-logs-*"], "privileges": ["read", "write", "delete_index"]}]
    )
    assert p["index"]["sentinel-logs-*"] == {"read": True, "write": False, "delete_index": False}
    with pytest.raises(AuthorizationException):
        app.index(index="sentinel-logs-permission-test", document={"message": "must be refused"})


def test_es_writer_is_limited_to_sentinel_logs():
    w = es("ES_INGEST")
    p = w.security.has_privileges(
        cluster=["manage_index_templates", "manage_security"],
        index=[
            {"names": ["sentinel-logs-*"], "privileges": ["write", "create_index"]},
            {"names": ["bench-logs"], "privileges": ["read", "write"]},
        ],
    )
    assert p["cluster"] == {"manage_index_templates": True, "manage_security": False}
    assert p["index"]["sentinel-logs-*"] == {"write": True, "create_index": True}
    assert p["index"]["bench-logs"] == {"read": False, "write": False}
