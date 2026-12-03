"""Dashboard roles: everyone is a read-only viewer; operators sign in to decide actions.

Kept free of Streamlit so it can be unit-tested. The page stores an `AuthState` in
`st.session_state` and calls `decide` / `resolve`, which refuse anything a viewer tries.

- OPERATOR_PASSWORD (in .env) enables the operator login; when it is empty the dashboard
  stays read-only for everyone (fail safe).
- Every operator change is written by the storage layer to the `audit` collection with
  actor `operator:<name>`.
"""

from __future__ import annotations

import hmac
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

VIEWER = "viewer"
OPERATOR = "operator"
MAX_FAILURES = 5
LOCKOUT_S = 30
_NAME_OK = re.compile(r"[^A-Za-z0-9 ._-]")


class IncidentStore(Protocol):
    def decide_action(
        self, incident_id: str, action_id: str, decision: str, actor: str
    ) -> bool: ...

    def update_incident(
        self, incident_id: str, fields: dict[str, Any], actor: str = ...
    ) -> bool: ...


@dataclass
class AuthState:
    role: str = VIEWER
    actor: str = "viewer"
    failures: int = 0
    locked_until: float = 0.0
    history: list[str] = field(default_factory=list)

    @property
    def is_operator(self) -> bool:
        return self.role == OPERATOR


def login_enabled(operator_password: str) -> bool:
    return bool(operator_password)


def clean_name(name: str) -> str:
    """Operator name as stored in the audit trail: safe characters only, at most 40."""
    return _NAME_OK.sub("", name).strip()[:40]


def login(state: AuthState, name: str, password: str, operator_password: str,
          now: float | None = None) -> str:
    """Try to sign in as operator. Returns a message for the page; updates `state`."""
    now = time.time() if now is None else now
    if not login_enabled(operator_password):
        return "Operator login is disabled (OPERATOR_PASSWORD is not set): read-only dashboard."
    if now < state.locked_until:
        return f"Too many failed attempts: try again in {state.locked_until - now:.0f} s."
    who = clean_name(name)
    if not who:
        return "Enter your name: it is recorded with every decision."
    if not hmac.compare_digest(password.encode(), operator_password.encode()):
        state.failures += 1
        if state.failures >= MAX_FAILURES:
            state.locked_until, state.failures = now + LOCKOUT_S, 0
            return f"Wrong password. Login locked for {LOCKOUT_S} s."
        return "Wrong password."
    state.role, state.actor, state.failures = OPERATOR, f"operator:{who}", 0
    return f"Signed in as {who}."


def logout(state: AuthState) -> None:
    state.role, state.actor = VIEWER, "viewer"


def require_operator(state: AuthState) -> str:
    if not state.is_operator:
        raise PermissionError("only a signed-in operator can change incidents")
    return state.actor


def decide(state: AuthState, store: IncidentStore, incident_id: str,
           action: dict[str, Any], decision: str) -> bool:
    """Approve or reject one proposed action, atomically (storage `decide_action`).

    Returns True if this call decided it, False if someone else did first.
    """
    actor = require_operator(state)
    if decision not in ("approved", "rejected"):
        raise ValueError(f"unknown decision {decision!r}")
    action_id = action.get("id")
    if not action_id:
        raise ValueError("this action has no id (created before action ids existed)")
    return store.decide_action(incident_id, action_id, decision, actor)


def resolve(state: AuthState, store: IncidentStore, incident_id: str) -> bool:
    actor = require_operator(state)
    return store.update_incident(incident_id, {"status": "resolved"}, actor=actor)


# "analyzing" is left out: the analyzer owns that incident and would set it back to
# action_proposed when it finishes.
BULK_RESOLVABLE = ("open", "action_proposed")


def resolvable(incidents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [inc for inc in incidents if inc.get("status") in BULK_RESOLVABLE and inc.get("id")]


def resolve_all(state: AuthState, store: IncidentStore, incidents: list[dict[str, Any]]) -> int:
    """Resolve every open / action_proposed incident in `incidents`, one audited update each
    (actor = the operator). Used to start a demo from a clean page. Returns how many."""
    actor = require_operator(state)
    done = 0
    for inc in resolvable(incidents):
        if store.update_incident(inc["id"], {"status": "resolved"}, actor=actor):
            done += 1
    return done


def can_decide(state: AuthState, action: dict[str, Any]) -> bool:
    """Whether the page should show Approve / Reject for this action."""
    return (
        state.is_operator
        and action.get("mode") == "operator"
        and action.get("status", "proposed") == "proposed"
        and bool(action.get("id"))
    )
