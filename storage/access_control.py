"""Least-privilege database users (D9). Idempotent: safe to run at every `docker compose up`.

Runs as the one-shot `db-users` service of docker-compose.data.yml, connected with the
admin accounts. Each part is skipped while its passwords are empty in .env, so the stack
keeps working with the admin accounts until access control is switched on.
A user is created only when both its *_USERNAME and *_PASSWORD are set.

MongoDB (database `sentinel`), suggested names in .env.example
  sentinel_ingest    consumers: readWrite + dbAdmin (indexes, TTL changes)
  sentinel_app       detector / analyzer / dashboard: read everything, write only
                     incidents, experiments and audit
  sentinel_readonly  natural-language query page: read only
Elasticsearch (only when ES_SECURITY_ENABLED=true)
  sentinel_ingest    write sentinel-logs-*, manage its index template
  sentinel_app       read sentinel-logs-*
  kibana_system      password set so Kibana can start with security on
Redis users are defined at Redis start-up (infra/redis/start.sh), Neo4j Community has a
single user and no roles (documented in docs/security.md).

  python -m storage.access_control          # apply
  python -m storage.access_control --check  # show what exists, change nothing
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

DB = os.environ.get("MONGODB_DB", "sentinel")
APP_WRITABLE = ("incidents", "experiments", "audit")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


# ----------------------------------------------------------------------- MongoDB
def mongo_specs() -> list[dict[str, Any]]:
    """Users to create, from the environment (users without a password are skipped)."""
    specs = [
        {
            "user": _env("MONGO_INGEST_USERNAME"),
            "pwd": _env("MONGO_INGEST_PASSWORD"),
            "roles": [{"role": "readWrite", "db": DB}, {"role": "dbAdmin", "db": DB}],
        },
        {
            "user": _env("MONGO_APP_USERNAME"),
            "pwd": _env("MONGO_APP_PASSWORD"),
            "roles": [{"role": "sentinel_app", "db": "admin"}],
        },
        {
            "user": _env("MONGO_READONLY_USERNAME"),
            "pwd": _env("MONGO_READONLY_PASSWORD"),
            "roles": [{"role": "read", "db": DB}],
        },
    ]
    return [s for s in specs if s["user"] and s["pwd"]]


def app_role_privileges() -> list[dict[str, Any]]:
    privileges = [
        {
            "resource": {"db": DB, "collection": ""},
            "actions": ["find", "listCollections", "listIndexes", "collStats", "dbStats"],
        }
    ]
    privileges += [
        {"resource": {"db": DB, "collection": c}, "actions": ["insert", "update"]}
        for c in APP_WRITABLE
    ]
    return privileges


def apply_mongo(admin_uri: str, check: bool = False) -> list[str]:
    from pymongo import MongoClient

    specs = mongo_specs()
    if not specs:
        return ["mongodb: no MONGO_*_USERNAME/PASSWORD pair set, nothing to do"]
    admin = MongoClient(admin_uri, serverSelectionTimeoutMS=10_000)["admin"]
    existing = {u["user"] for u in admin.command("usersInfo")["users"]}
    roles = {r["role"] for r in admin.command("rolesInfo", 1)["roles"]}
    log = []
    if check:
        return [
            f"mongodb user {s['user']}: {'exists' if s['user'] in existing else 'MISSING'}"
            for s in specs
        ]
    role_cmd = "updateRole" if "sentinel_app" in roles else "createRole"
    if role_cmd == "createRole":
        admin.command("createRole", "sentinel_app", privileges=app_role_privileges(), roles=[])
    else:
        admin.command("updateRole", "sentinel_app", privileges=app_role_privileges(), roles=[])
    log.append(f"mongodb role sentinel_app: {role_cmd}")
    for s in specs:
        if s["user"] in existing:
            admin.command("updateUser", s["user"], pwd=s["pwd"], roles=s["roles"])
            log.append(f"mongodb user {s['user']}: updated")
        else:
            admin.command("createUser", s["user"], pwd=s["pwd"], roles=s["roles"])
            log.append(f"mongodb user {s['user']}: created")
    return log


# ----------------------------------------------------------------- Elasticsearch
ES_ROLES: dict[str, dict[str, Any]] = {
    "sentinel_logs_writer": {
        "cluster": ["monitor", "manage_index_templates"],
        "indices": [
            {
                "names": ["sentinel-logs-*"],
                "privileges": [
                    "create_index",
                    "create_doc",
                    "index",
                    "write",
                    "delete_index",
                    "view_index_metadata",
                    "read",
                ],
            }
        ],
    },
    "sentinel_logs_reader": {
        "cluster": ["monitor"],
        "indices": [{"names": ["sentinel-logs-*"], "privileges": ["read", "view_index_metadata"]}],
    },
}


def es_users() -> list[tuple[str, str, list[str]]]:
    users = [
        (_env("ES_INGEST_USERNAME"), _env("ES_INGEST_PASSWORD"), ["sentinel_logs_writer"]),
        (_env("ES_APP_USERNAME"), _env("ES_APP_PASSWORD"), ["sentinel_logs_reader"]),
    ]
    return [u for u in users if u[0] and u[1]]


def apply_elasticsearch(url: str, elastic_password: str, check: bool = False) -> list[str]:
    if _env("ES_SECURITY_ENABLED", "false").lower() != "true":
        return ["elasticsearch: ES_SECURITY_ENABLED is not true, nothing to do"]
    if not elastic_password:
        raise SystemExit("ES_SECURITY_ENABLED=true needs ELASTIC_PASSWORD")
    from elasticsearch import Elasticsearch

    es = Elasticsearch(url, basic_auth=("elastic", elastic_password), request_timeout=30)
    log = []
    if check:
        names = set(es.security.get_user().body)
        return [
            f"elasticsearch user {u}: {'exists' if u in names else 'MISSING'}"
            for u, _, _ in es_users()
        ]
    for name, body in ES_ROLES.items():
        es.security.put_role(name=name, **body)
        log.append(f"elasticsearch role {name}: put")
    for user, pwd, roles in es_users():
        es.security.put_user(username=user, password=pwd, roles=roles)
        log.append(f"elasticsearch user {user}: put")
    kibana = _env("KIBANA_SYSTEM_PASSWORD")
    if kibana:
        es.security.change_password(username="kibana_system", password=kibana)
        log.append("elasticsearch user kibana_system: password set")
    return log


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--check", action="store_true", help="report only, change nothing")
    a = ap.parse_args(argv)
    admin_uri = _env("MONGODB_ADMIN_URI") or _env("MONGODB_URI")
    es_url = _env("ELASTICSEARCH_URL", "http://elasticsearch:9200")
    try:
        lines = apply_mongo(admin_uri, a.check)
        lines += apply_elasticsearch(es_url, _env("ELASTIC_PASSWORD"), a.check)
    except Exception as exc:
        print(f"access control failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print("\n".join(lines))


if __name__ == "__main__":
    main()
