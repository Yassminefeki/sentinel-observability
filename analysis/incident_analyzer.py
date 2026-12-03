"""Incident analyzer and action runner.

Each cycle:
1. claim open incidents one by one: evidence -> LLM report -> proposed actions, and run the
   automatic actions (notify, annotate) at once;
2. execute the actions an operator approved on the dashboard since the last cycle.
"""

from __future__ import annotations

import time
from typing import Any

from analysis import actions, evidence_builder, llm_client, trust
from analysis.flags import FlagStore
from common.config import get_settings, setup_logging
from common.connectivity import startup_check
from storage import mongodb, redis_store

log = setup_logging("analyzer")
POLL_INTERVAL_S = 20
MAX_ATTEMPTS = 3


def get_executor() -> actions.Executor:
    return actions.Executor(redis_store.get_client(), FlagStore(get_settings().demo_flagd_file))


def _active_flags(executor: actions.Executor, service: str) -> dict[str, str]:
    try:
        return executor.flags.active_for(service) if executor.flags.available() else {}
    except Exception as exc:  # unreadable flag file must not block the analysis
        log.warning("cannot read demo flags: %s", exc)
        return {}


def analyze(incident: dict[str, Any], executor: actions.Executor) -> dict[str, Any]:
    """Return the fields to store on the incident; runs the automatic actions."""
    evidence = evidence_builder.build_evidence(incident)
    score = trust.trust_score(incident, evidence)
    evidence["trust"] = score
    prompt = evidence_builder.evidence_to_prompt(evidence)
    report = llm_client.generate(prompt)
    active = _active_flags(executor, incident.get("service", ""))
    auto = get_settings().auto_rollback and trust.allows_auto_rollback(incident, score)
    proposed = actions.propose_actions(incident, report, active, auto_rollback=auto)
    return {
        "status": "action_proposed",
        "trust": score,
        "detection_confidence": trust.detection_confidence(incident),
        "report": report,
        "actions": [executor.run(a.to_dict(), incident) for a in proposed],
        "llm_model": get_settings().llm_model or "fallback",
        "offline_report": report.startswith("[offline fallback"),
    }


def process_one(executor: actions.Executor) -> bool:
    """Analyze the oldest open incident. Return False when there was none."""
    incident = mongodb.claim_open_incident()
    if incident is None:
        return False
    incident_id = incident["id"]
    try:
        fields = analyze(incident, executor)
    except Exception as exc:
        attempts = int(incident.get("analysis_attempts", 0)) + 1
        log.exception("analysis of %s failed (attempt %d)", incident_id, attempts)
        fields = {"analysis_attempts": attempts, "analysis_error": str(exc)[:300]}
        if attempts < MAX_ATTEMPTS:
            fields["status"] = "open"  # retried on the next cycle
        else:
            proposed = actions.propose_actions(incident)
            fields |= {
                "status": "action_proposed",
                "report": f"Automatic analysis failed: {exc}",
                "actions": [executor.run(a.to_dict(), incident) for a in proposed],
            }
    mongodb.update_incident(incident_id, fields)
    log.info(
        "incident %s (%s/%s) -> %s",
        incident_id,
        incident.get("service"),
        incident.get("metric"),
        fields.get("status"),
    )
    return True


MAX_ACTIONS_PER_CYCLE = 20


def execute_approved(executor: actions.Executor, limit: int = MAX_ACTIONS_PER_CYCLE) -> int:
    """Run the actions approved on the dashboard, one atomic step at a time.

    storage `claim_approved_action` moves one action approved -> executing (only one
    analyzer can win it), the executor runs it, and `finish_action` records done / manual /
    failed with the result. Only that action is written; the rest of the incident is never
    rewritten. Returns how many actions were executed.
    """
    executed = 0
    while executed < limit:
        claimed = mongodb.claim_approved_action(actor="analyzer")
        if claimed is None:
            break
        incident, action = claimed
        outcome = executor.run({**action, "status": "approved"}, incident)
        status = outcome.get("status")
        if status not in ("done", "manual", "failed"):  # the executor refused to run it
            status, outcome = "failed", {"result": "executor did not run the action"}
        mongodb.finish_action(incident["id"], action["id"], status, outcome.get("result"))
        executed += 1
        log.info(
            "action %s on %s -> %s: %s",
            action.get("kind"),
            action.get("target"),
            status,
            outcome.get("result"),
        )
    return executed


def main() -> None:
    log.info("analyzer started (interval %ss)", POLL_INTERVAL_S)
    # Neo4j and Elasticsearch only feed the evidence: without them reports are weaker,
    # but incidents are still analyzed and actions still run.
    startup_check("analyzer", ["mongodb", "redis"], log, optional=["neo4j", "elasticsearch"])
    executor = get_executor()
    if not executor.flags.available():
        log.warning(
            "demo flag file not found at %s: disable_feature_flags will not be proposed",
            executor.flags.path,
        )
    while True:
        try:
            while process_one(executor):
                pass
            execute_approved(executor)
        except Exception:
            log.exception("analysis cycle failed")
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
