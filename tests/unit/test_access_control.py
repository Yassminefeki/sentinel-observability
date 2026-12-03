import subprocess
from pathlib import Path

from storage import access_control

START_SH = Path(__file__).resolve().parents[2] / "infra" / "redis" / "start.sh"


def test_no_users_without_both_username_and_password(monkeypatch):
    for var in (
        "MONGO_INGEST_USERNAME",
        "MONGO_INGEST_PASSWORD",
        "MONGO_APP_USERNAME",
        "MONGO_APP_PASSWORD",
        "MONGO_READONLY_USERNAME",
        "MONGO_READONLY_PASSWORD",
        "ES_INGEST_USERNAME",
        "ES_INGEST_PASSWORD",
        "ES_APP_USERNAME",
        "ES_APP_PASSWORD",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MONGO_INGEST_PASSWORD", "only-a-password")
    assert access_control.mongo_specs() == []
    assert access_control.es_users() == []


def test_mongo_specs(monkeypatch):
    monkeypatch.setenv("MONGO_INGEST_USERNAME", "sentinel_ingest")
    monkeypatch.setenv("MONGO_INGEST_PASSWORD", "a")
    monkeypatch.setenv("MONGO_APP_USERNAME", "sentinel_app")
    monkeypatch.setenv("MONGO_APP_PASSWORD", "b")
    monkeypatch.delenv("MONGO_READONLY_PASSWORD", raising=False)
    specs = {s["user"]: s for s in access_control.mongo_specs()}
    assert set(specs) == {"sentinel_ingest", "sentinel_app"}
    assert {"role": "dbAdmin", "db": "sentinel"} in specs["sentinel_ingest"]["roles"]
    assert specs["sentinel_app"]["roles"] == [{"role": "sentinel_app", "db": "admin"}]


def test_app_role_writes_only_its_collections():
    privs = access_control.app_role_privileges()
    writable = {p["resource"]["collection"] for p in privs if "insert" in p["actions"]}
    assert writable == {"incidents", "experiments", "audit"}
    db_wide = [p for p in privs if p["resource"]["collection"] == ""]
    assert db_wide and "insert" not in db_wide[0]["actions"]


def test_elasticsearch_is_skipped_while_security_is_off(monkeypatch):
    monkeypatch.setenv("ES_SECURITY_ENABLED", "false")
    assert "nothing to do" in access_control.apply_elasticsearch("http://x:9200", "")[0]


def _redis_args(env: dict) -> list[str]:
    out = subprocess.run(
        ["sh", str(START_SH)],
        env={"REDIS_DRY_RUN": "1", **env},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.split("\n")


def test_redis_start_script_unchanged_without_users():
    args = _redis_args({"REDIS_PASSWORD": "adm"})
    assert "--user" not in args and args[:3] == ["redis-server", "--requirepass", "adm"]


def test_redis_start_script_adds_acl_users():
    args = _redis_args(
        {
            "REDIS_PASSWORD": "adm",
            "REDIS_INGEST_USERNAME": "ing",
            "REDIS_INGEST_PASSWORD": "p1",
            "REDIS_APP_USERNAME": "app",
            "REDIS_APP_PASSWORD": "p2",
        }
    )
    assert args.count("--user") == 2 and ">p1" in args and ">p2" in args
    assert "-@dangerous" in args
    # app user: read-only root, writes only through the two selectors
    assert "(~incident:* +get +exists +ttl +set +expire +del)" in args
    assert "(~sentinel:notifications +lpush +ltrim +expire)" in args
    app = args[args.index("app") :]
    root_rules = app[: next(i for i, a in enumerate(app) if a.startswith("("))]
    assert not {"+set", "+del", "+expire", "+@write"} & set(root_rules)
