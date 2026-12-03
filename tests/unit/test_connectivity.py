import logging

import pytest
from neo4j.exceptions import AuthError, ServiceUnavailable
from pymongo.errors import OperationFailure, ServerSelectionTimeoutError
from redis.exceptions import AuthenticationError, NoPermissionError, ResponseError
from redis.exceptions import ConnectionError as RedisConnectionError

from common import connectivity as c

SECRET = "s3cr3t-Pa55word"


def es_error(name, text):
    """Elasticsearch's ApiError needs a live response; the classifier only uses the class
    name and the message, so a class with the same name is enough."""
    return type(name, (Exception,), {})(text)


@pytest.mark.parametrize(
    "exc, kind",
    [
        (OperationFailure("Authentication failed.", code=18), c.AUTH),
        (OperationFailure("Command find requires authentication", code=13), c.MISSING),
        (
            OperationFailure(
                "not authorized on sentinel to execute command { update: ... }", code=13
            ),
            c.PERMISSION,
        ),
        (ServerSelectionTimeoutError("100.66.211.28:27017: timed out"), c.UNREACHABLE),
        (AuthenticationError("invalid username-password pair or user is disabled."), c.AUTH),
        (ResponseError("NOAUTH Authentication required."), c.MISSING),
        (NoPermissionError("No permissions to access a key"), c.PERMISSION),
        (RedisConnectionError("Error 111 connecting to 100.66.211.28:6379."), c.UNREACHABLE),
        (AuthError("The client is unauthorized due to authentication failure."), c.AUTH),
        (ServiceUnavailable("Couldn't connect to 100.66.211.28:7687"), c.UNREACHABLE),
        (
            es_error(
                "AuthenticationException",
                "AuthenticationException(401, 'security_exception', 'unable to authenticate user "
                "[sentinel_app]')",
            ),
            c.AUTH,
        ),
        (
            es_error(
                "AuthenticationException",
                "AuthenticationException(401, 'security_exception', 'missing authentication "
                "credentials for REST request')",
            ),
            c.MISSING,
        ),
        (
            es_error(
                "AuthorizationException",
                "AuthorizationException(403, 'security_exception', 'action [indices:data/read] "
                "is unauthorized for user [x]')",
            ),
            c.PERMISSION,
        ),
        (es_error("ConnectionError", "Connection refused"), c.UNREACHABLE),
    ],
)
def test_every_driver_error_is_classified(exc, kind):
    assert c.classify(exc) == kind


def test_user_comes_from_the_uri_without_the_password():
    assert c.uri_user(f"mongodb://sentinel_app:{SECRET}@100.66.211.28:27017/") == "sentinel_app"
    assert c.uri_user(f"redis://sentinel_app:{SECRET}@100.66.211.28:6379/0") == "sentinel_app"
    assert c.uri_user(f"redis://:{SECRET}@100.66.211.28:6379/0") == ""
    assert c.uri_user("not a uri") == ""


def test_messages_name_the_variable_and_never_the_password():
    for status in (c.AUTH, c.MISSING, c.PERMISSION, c.UNREACHABLE):
        r = c.CheckResult("mongodb", status, "sentinel_app", "timed out")
        msg = r.message()
        assert "MongoDB" in msg and SECRET not in msg
        if status != c.UNREACHABLE:
            assert "MONGODB_URI" in msg or "data node owner" in msg
    assert "ELASTICSEARCH_USERNAME" in c.CheckResult("elasticsearch", c.MISSING, "").message()


def fake_probes(**outcomes):
    def probe(exc):
        def run():
            if exc:
                raise exc

        return run

    return {store: (probe(exc), "sentinel_app") for store, exc in outcomes.items()}


def test_wrong_credentials_stop_the_service_with_a_clear_log(caplog):
    exits = []
    probes = fake_probes(mongodb=OperationFailure("Authentication failed.", code=18), redis=None)
    with caplog.at_level(logging.INFO):
        c.startup_check(
            "detector",
            ["mongodb", "redis"],
            logging.getLogger("t"),
            probes=probes,
            exit_fn=exits.append,
        )
    assert exits == [c.EXIT_CONFIG]
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("MongoDB: authentication failed for user 'sentinel_app'" in e for e in errors)
    assert any("detector stopped" in e for e in errors)
    assert any("Redis: connected" in r.getMessage() for r in caplog.records)


def test_unreachable_database_only_warns(caplog):
    exits = []
    probes = fake_probes(mongodb=ServerSelectionTimeoutError("timed out"), redis=None)
    with caplog.at_level(logging.INFO):
        results = c.startup_check(
            "detector",
            ["mongodb", "redis"],
            logging.getLogger("t"),
            probes=probes,
            exit_fn=exits.append,
        )
    assert exits == [] and results[0].status == c.UNREACHABLE
    assert any(
        "keep retrying" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING
    )


def test_optional_database_with_bad_credentials_does_not_stop(caplog):
    exits = []
    probes = fake_probes(
        mongodb=None,
        redis=None,
        elasticsearch=es_error("AuthenticationException", "missing authentication credentials"),
    )
    with caplog.at_level(logging.INFO):
        c.startup_check(
            "analyzer",
            ["mongodb", "redis"],
            logging.getLogger("t"),
            optional=["elasticsearch"],
            probes=probes,
            exit_fn=exits.append,
        )
    assert exits == []
    assert any("Running without it" in r.getMessage() for r in caplog.records)
