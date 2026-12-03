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
    status: str = "proposed"  # proposed | approved | rejected | done

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "mode": self.mode.value,
            "reason": self.reason,
            "params": self.params,
            "status": self.status,
        }


# Only low-risk actions may run without an operator.
AUTOMATIC_KINDS = {"notify", "annotate"}


def propose_actions(incident: dict[str, Any], report: str = "") -> list[Action]:
    """Rule-based proposals from the incident metric (the LLM report is attached, not parsed)."""
    service = incident.get("service", "unknown")
    metric = incident.get("metric", "")
    value = incident.get("value")
    proposals = [
        Action("notify", service, ApprovalMode.AUTOMATIC, f"{metric} anomaly ({value})"),
        Action("annotate", service, ApprovalMode.AUTOMATIC, "attach the analysis report"),
    ]
    if metric == "error_rate":
        proposals += [
            Action("rollback_or_disable_feature_flag", service, ApprovalMode.OPERATOR,
                   "error rate above baseline: check recent changes and feature flags"),
            Action("restart_service", service, ApprovalMode.OPERATOR,
                   "errors persist after the flag check"),
        ]
    elif metric == "p95_ms":
        proposals += [
            Action("scale_out", service, ApprovalMode.OPERATOR,
                   "latency above baseline: add capacity", {"replicas": "+1"}),
            Action("check_downstream", service, ApprovalMode.OPERATOR,
                   "latency may come from a slow dependency"),
        ]
    elif metric == "request_rate":
        proposals.append(
            Action("check_upstream_traffic", service, ApprovalMode.OPERATOR,
                   "traffic changed sharply: check callers and the load generator")
        )
    for a in proposals:
        if a.kind not in AUTOMATIC_KINDS:
            a.mode = ApprovalMode.OPERATOR
    return proposals


def execute(action: Action, approved: bool = False) -> bool:
    """TODO: execute the action. Operator actions require explicit approval."""
    if action.mode is ApprovalMode.OPERATOR and not approved:
        return False
    return True
