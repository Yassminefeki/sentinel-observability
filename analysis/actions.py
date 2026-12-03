"""Action engine: proposes actions for an incident and executes the ones allowed to run.

- Automatic actions (notify, annotate) run as soon as the analyzer proposes them.
- Operator actions run only after an operator approves them on the dashboard; the
  analyzer executes approved actions on its next cycle.
- Only `disable_feature_flags` has a real effect (it switches the demo's fault flags off);
  restart/scale/check actions are guidance for the operator and are marked "manual".

Action status: proposed -> (approved | rejected) -> (done | manual | failed).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from analysis.flags import FlagStore

log = logging.getLogger(__name__)

NOTIFICATIONS_KEY = "sentinel:notifications"
NOTIFICATIONS_MAX = 200
NOTIFICATIONS_TTL_S = 24 * 3600  # Redis runs with noeviction: every app key needs a TTL


def format_value(metric: str, value: Any) -> str:
    """Readable metric value for notifications: 50%, 412 ms, 1.23/s."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return str(value)
    if metric == "error_rate":
        return f"{value:.0%}"
    if metric.endswith("_ms"):
        return f"{value:.0f} ms"
    if metric == "request_rate":
        return f"{value:.2f}/s"
    return f"{value:.4g}"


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
    status: str = "proposed"
    result: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "target": self.target,
            "mode": self.mode.value,
            "reason": self.reason,
            "params": self.params,
            "status": self.status,
            "result": self.result,
        }


# Only low-risk actions may run without an operator.
AUTOMATIC_KINDS = {"notify", "annotate"}
# Kinds the engine can actually perform; every other kind is guidance for the operator.
EXECUTABLE_KINDS = AUTOMATIC_KINDS | {"disable_feature_flags"}


def propose_actions(
    incident: dict[str, Any],
    report: str = "",
    active_flags: dict[str, str] | None = None,
    auto_rollback: bool = False,
) -> list[Action]:
    """Rule-based proposals from the incident metric and the demo flags currently on.

    `auto_rollback` (decided by the caller from the trust score and detection confidence)
    lets the flag rollback run without an operator; every other action keeps its mode.
    """
    service = incident.get("service", "unknown")
    metric = incident.get("metric", "")
    shown = format_value(metric, incident.get("value"))
    auto_kinds = AUTOMATIC_KINDS | ({"disable_feature_flags"} if auto_rollback else set())
    proposals = [
        Action("notify", service, ApprovalMode.AUTOMATIC, f"{metric} anomaly ({shown})"),
        Action("annotate", service, ApprovalMode.AUTOMATIC, "attach the analysis report"),
    ]
    if active_flags:
        names = ", ".join(f"{k}={v}" for k, v in sorted(active_flags.items()))
        rollback = Action(
            "disable_feature_flags",
            service,
            ApprovalMode.OPERATOR,
            f"fault flags related to {service} are on: {names}",
            {"flags": sorted(active_flags)},
        )
        if auto_rollback:
            rollback.mode = ApprovalMode.AUTOMATIC
            rollback.reason += " (automatic: high trust score and detection confidence)"
        proposals.append(rollback)
    if metric == "error_rate":
        if not active_flags:
            proposals.append(
                Action(
                    "check_recent_changes",
                    service,
                    ApprovalMode.OPERATOR,
                    "error rate above baseline: check recent deploys and configuration",
                )
            )
        proposals.append(
            Action(
                "restart_service",
                service,
                ApprovalMode.OPERATOR,
                "errors persist after the change is reverted",
            )
        )
    elif metric == "p95_ms":
        proposals += [
            Action(
                "scale_out",
                service,
                ApprovalMode.OPERATOR,
                "latency above baseline: add capacity",
                {"replicas": "+1"},
            ),
            Action(
                "check_downstream",
                service,
                ApprovalMode.OPERATOR,
                "latency may come from a slow dependency",
            ),
        ]
    elif metric == "request_rate":
        proposals.append(
            Action(
                "check_upstream_traffic",
                service,
                ApprovalMode.OPERATOR,
                "traffic changed sharply: check callers and the load generator",
            )
        )
    for a in proposals:
        if a.kind not in auto_kinds:
            a.mode = ApprovalMode.OPERATOR
    return proposals


class Executor:
    """Performs actions. `redis_client` and `flags` are injected so tests can fake them."""

    def __init__(self, redis_client: Any, flags: FlagStore) -> None:
        self.redis = redis_client
        self.flags = flags

    def run(self, action: dict[str, Any], incident: dict[str, Any]) -> dict[str, Any]:
        """Execute one action dict if allowed; return the updated dict (never raises)."""
        kind, status = action.get("kind"), action.get("status", "proposed")
        allowed = status == "approved" or (
            status == "proposed" and action.get("mode") == ApprovalMode.AUTOMATIC
        )
        if not allowed:
            return action
        try:
            if kind not in EXECUTABLE_KINDS:
                return {
                    **action,
                    "status": "manual",
                    "result": "no automation for this action: perform it manually",
                }
            result = getattr(self, f"_{kind}")(action, incident)
            return {**action, "status": "done", "result": result}
        except Exception as exc:
            log.warning("action %s on %s failed: %s", kind, action.get("target"), exc)
            return {**action, "status": "failed", "result": f"{type(exc).__name__}: {exc}"[:300]}

    def _notify(self, action: dict[str, Any], incident: dict[str, Any]) -> str:
        message = json.dumps(
            {
                "time": time.time(),
                "incident_id": incident.get("id"),
                "service": incident.get("service"),
                "metric": incident.get("metric"),
                "value": incident.get("value"),
                "text": action.get("reason"),
            },
            default=str,
        )
        pipe = self.redis.pipeline()
        pipe.lpush(NOTIFICATIONS_KEY, message)
        pipe.ltrim(NOTIFICATIONS_KEY, 0, NOTIFICATIONS_MAX - 1)
        pipe.expire(NOTIFICATIONS_KEY, NOTIFICATIONS_TTL_S)
        pipe.publish(NOTIFICATIONS_KEY, message)
        pipe.execute()
        return "notification published"

    def _annotate(self, action: dict[str, Any], incident: dict[str, Any]) -> str:
        return "report attached to the incident"

    def _disable_feature_flags(self, action: dict[str, Any], incident: dict[str, Any]) -> str:
        if not self.flags.available():
            raise FileNotFoundError(f"flag file not mounted at {self.flags.path}")
        previous = self.flags.disable(list(action.get("params", {}).get("flags", [])))
        if not previous:
            return "flags were already off"
        return "switched off: " + ", ".join(f"{k} (was {v})" for k, v in previous.items())


def recent_notifications(redis_client: Any, n: int = 20) -> list[dict[str, Any]]:
    return [json.loads(x) for x in redis_client.lrange(NOTIFICATIONS_KEY, 0, n - 1)]
