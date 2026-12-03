import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("credentials", ROOT / "scripts" / "credentials.py")
cred = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cred)

WEEK1_ENV = """# data node
NOUR_TS_IP=100.66.211.28
MONGO_ROOT_USERNAME=sentinel
MONGO_ROOT_PASSWORD=root-secret
NEO4J_PASSWORD=neo4j-secret
MONGO_APP_USERNAME=
ES_SECURITY_ENABLED=false
"""


def counter():
    n = iter(range(100))
    return lambda: f"pw{next(n)}"


def test_fill_sets_only_empty_or_missing_values_and_keeps_the_rest():
    text, filled = cred.fill(WEEK1_ENV, password=counter())
    env = cred.parse_env(text)
    assert env["MONGO_ROOT_PASSWORD"] == "root-secret"  # untouched
    assert env["MONGO_APP_USERNAME"] == "sentinel_app"  # filled in place
    assert env["ES_SECURITY_ENABLED"] == "true"
    assert all(env[k].startswith("pw") for k in cred.PASSWORDS)
    assert len({env[k] for k in cred.PASSWORDS}) == len(cred.PASSWORDS)  # all different
    assert text.count("MONGO_APP_USERNAME=") == 1 and text.startswith("# data node")
    assert set(filled) == set(cred.USERNAMES) | set(cred.PASSWORDS) | {"ES_SECURITY_ENABLED"}


def test_fill_never_rotates_existing_values():
    text, _ = cred.fill(WEEK1_ENV, password=counter())
    again, filled = cred.fill(text, password=lambda: "NEW")
    assert filled == [] and again == text


def test_real_passwords_are_long_and_uri_safe():
    text, _ = cred.fill("")
    for k in cred.PASSWORDS:
        v = cred.parse_env(text)[k]
        assert len(v) >= 30 and all(c.isalnum() or c in "-_" for c in v)


def test_app_block():
    text, _ = cred.fill(WEEK1_ENV, password=counter())
    block = cred.app_block(cred.parse_env(text))
    env = cred.parse_env(block)
    assert env["MONGODB_URI"].startswith("mongodb://sentinel_app:pw")
    assert env["MONGODB_URI"].endswith("@100.66.211.28:27017/?authSource=admin")
    assert env["REDIS_URL"].startswith("redis://sentinel_app:")
    assert env["ELASTICSEARCH_USERNAME"] == "sentinel_app"
    assert env["NEO4J_PASSWORD"] == "neo4j-secret"
    assert "root-secret" not in block  # admin credentials never leave the data node


def test_app_block_refuses_incomplete_env():
    with pytest.raises(SystemExit):
        cred.app_block(cred.parse_env(WEEK1_ENV))
