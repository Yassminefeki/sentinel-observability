"""Action engine: proposes automatic or operator-approved remediation actions."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ApprovalMode(StrEnum):
    AUTOMATIC = "automatic"
    OPERATOR = "operator"


@dataclass
class Action:
    kind: str
    target: str
    mode: ApprovalMode
    reason: str
    params: dict[str, Any] = field(default_factory=dict)


# Only low-risk actions may run without an operator.
AUTOMATIC_KINDS = {"notify", "annotate"}


def propose_actions(incident: dict[str, Any], report: str) -> list[Action]:
    """TODO: derive actions from the incident and LLM report (rules first, then LLM hints)."""
    service = incident.get("service", "unknown")
    proposals = [
        Action("notify", service, ApprovalMode.AUTOMATIC, "incident opened"),
        Action("restart_service", service, ApprovalMode.OPERATOR, "anomaly persisted"),
    ]
    for a in proposals:
        if a.kind not in AUTOMATIC_KINDS:
            a.mode = ApprovalMode.OPERATOR
    return proposals


def execute(action: Action, approved: bool = False) -> bool:
    """TODO: execute the action. Operator actions require explicit approval."""
    if action.mode is ApprovalMode.OPERATOR and not approved:
        return False
    return True
