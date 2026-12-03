"""Start-up connection checks with clear, secret-free error messages.

Each app service checks the databases it needs before its first cycle:

- wrong or missing credentials, or a missing permission: one clear line per database (which
  database, which user, which `.env` variable to fix), then the service stops with exit
  code 78 (EX_CONFIG) instead of logging a traceback every 15 s;
- database unreachable (network, data node down): a warning, and the service starts anyway
  and keeps retrying, as before.

Passwords are never printed: messages only show the user name taken from the URI.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

EXIT_CONFIG = 78
OK, AUTH, PERMISSION, UNREACHABLE, MISSING = "ok", "auth", "permission", "unreachable", "missing"

ENV_HINT = {
    "mongodb": "MONGODB_URI",
    "redis": "REDIS_URL",
    "neo4j": "NEO4J_USER / NEO4J_PASSWORD",
    "elasticsearch": "ELASTICSEARCH_USERNAME / ELASTICSEARCH_PASSWORD",
}
LABEL = {"mongodb": "MongoDB", "redis": "Redis", "neo4j": "Neo4j", "elasticsearch": "Elasticsearch"}


@dataclass(frozen=True)
class CheckResult:
    store: str
    status: str
    user: str
    detail: str = ""

    @property
    def fatal(self) -> bool:
        return self.status in (AUTH, PERMISSION, MISSING)

    def message(self) -> str:
        name, hint = LABEL.get(self.store, self.store), ENV_HINT.get(self.store, "")
        who = f"user '{self.user}'" if self.user else "no user"
        if self.status == OK:
            return f"{name}: connected as {who}"
        if self.status == AUTH:
            return (
                f"{name}: authentication failed for {who}: wrong user name or password. "
                f"Check {hint} in .env."
            )
        if self.status == MISSING:
            return (
                f"{name}: no credentials set but the server requires them. "
                f"Set {hint} in .env (docs/security.md)."
            )
        if self.status == PERMISSION:
            return (
                f"{name}: {who} is not allowed to do what this service needs "
                f"({self.detail}). Ask the data node owner to check the role or ACL."
            )
        return f"{name}: unreachable ({self.detail}); will keep retrying."


def uri_user(uri: str) -> str:
    """User name from a connection URI, without the password."""
    try:
        return urlsplit(uri).username or ""
    except ValueError:
        return ""


MISSING_HINTS = (
    "missing authentication credentials",
    "noauth",
    "authentication required",
    "requires authentication",
)
AUTH_HINTS = (
    "authentication failed",
    "wrongpass",
    "invalid username-password",
    "unable to authenticate",
)
PERMISSION_HINTS = ("not authorized", "noperm", "no permissions", "is unauthorized for user")


def classify(exc: BaseException) -> str:
    """Map a client exception from any of the four drivers to a failure kind.

    Order matters: Elasticsearch's 403 text contains "unauthorized" and MongoDB's
    missing-credentials text contains "authentication", so exact types come first.
    """
    name = type(exc).__name__
    text = str(exc).lower()
    if name in ("NoPermissionError", "AuthorizationException"):
        return PERMISSION
    if any(h in text for h in MISSING_HINTS):
        return MISSING
    if (
        name in ("AuthenticationError", "AuthError", "AuthenticationException")
        or getattr(exc, "code", None) == 18
        or any(h in text for h in AUTH_HINTS)
    ):
        return AUTH
    if getattr(exc, "code", None) == 13 or any(h in text for h in PERMISSION_HINTS):
        return PERMISSION
    return UNREACHABLE


def check_store(store: str, probe: Callable[[], object], user: str) -> CheckResult:
    try:
        probe()
        return CheckResult(store, OK, user)
    except Exception as exc:  # each driver raises its own types
        return CheckResult(store, classify(exc), user, f"{type(exc).__name__}: {str(exc)[:120]}")


# ------------------------------------------------------------------ real probes
def _probes() -> dict[str, tuple[Callable[[], object], str]]:
    from common.config import get_settings

    s = get_settings()

    def mongo() -> object:
        from storage import mongodb

        return mongodb.get_db()["incidents"].find_one({}, {"_id": 1})  # needs auth + read

    def redis_() -> object:
        from storage import redis_store

        client = redis_store.get_client()
        client.ping()
        return client.exists("sentinel:services")  # needs read on sentinel:*

    def neo4j_() -> object:
        from storage import neo4j_store

        return neo4j_store.get_driver().verify_connectivity()

    def es() -> object:
        from storage import elastic

        return elastic.get_client().count(index="sentinel-logs-*")  # needs read

    return {
        "mongodb": (mongo, uri_user(s.mongodb_uri)),
        "redis": (redis_, uri_user(s.redis_url)),
        "neo4j": (neo4j_, s.neo4j_user),
        "elasticsearch": (es, os.environ.get("ELASTICSEARCH_USERNAME", "")),
    }


def check_all(
    stores: list[str],
    probes: dict[str, tuple[Callable[[], object], str]] | None = None,
) -> list[CheckResult]:
    probes = probes or _probes()
    return [check_store(s, *probes[s]) for s in stores]


def startup_check(
    service: str,
    required: list[str],
    log: logging.Logger,
    optional: list[str] | None = None,
    probes: dict[str, tuple[Callable[[], object], str]] | None = None,
    exit_fn: Callable[[int], object] = sys.exit,
) -> list[CheckResult]:
    """Log one line per database; stop the service on a credentials or permission problem
    with a `required` database. Problems with `optional` ones are logged as warnings."""
    optional = optional or []
    results = check_all(required + optional, probes)
    for r in results:
        if r.status == OK:
            log.info(r.message())
        elif r.fatal and r.store in required:
            log.error(r.message())
        else:
            suffix = " Running without it." if r.store in optional and r.fatal else ""
            log.warning(r.message() + suffix)
    fatal = [r for r in results if r.fatal and r.store in required]
    if fatal:
        log.error(
            "%s stopped: fix the credentials above, then restart it "
            "(docker compose -f docker-compose.app.yml up -d %s)",
            service,
            service,
        )
        exit_fn(EXIT_CONFIG)
    return results
