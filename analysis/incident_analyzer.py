"""Incident analyzer: claim open incident -> evidence -> LLM report -> proposed actions."""

from __future__ import annotations

import time
from typing import Any

from analysis import actions, evidence_builder, llm_client
from common.config import get_settings, setup_logging
from storage import mongodb

log = setup_logging("analyzer")
POLL_INTERVAL_S = 20
MAX_ATTEMPTS = 3


def analyze(incident: dict[str, Any]) -> dict[str, Any]:
    """Return the fields to store on the incident (does not write anything)."""
    evidence = evidence_builder.build_evidence(incident)
    prompt = evidence_builder.evidence_to_prompt(evidence)
    report = llm_client.generate(prompt)
    proposed = actions.propose_actions(incident, report)
    return {
        "status": "action_proposed",
        "report": report,
        "actions": [a.to_dict() for a in proposed],
        "llm_model": get_settings().llm_model or "fallback",
        "offline_report": report.startswith("[offline fallback"),
    }


def process_one() -> bool:
    """Analyze the oldest open incident. Return False when there was none."""
    incident = mongodb.claim_open_incident()
    if incident is None:
        return False
    incident_id = incident["id"]
    try:
        fields = analyze(incident)
    except Exception as exc:
        attempts = int(incident.get("analysis_attempts", 0)) + 1
        log.exception("analysis of %s failed (attempt %d)", incident_id, attempts)
        fields = {"analysis_attempts": attempts, "analysis_error": str(exc)[:300]}
        if attempts < MAX_ATTEMPTS:
            fields["status"] = "open"  # retried on the next cycle
        else:
            fields |= {
                "status": "action_proposed",
                "report": f"Automatic analysis failed: {exc}",
                "actions": [a.to_dict() for a in actions.propose_actions(incident)],
            }
    mongodb.update_incident(incident_id, fields)
    log.info("incident %s (%s/%s) -> %s", incident_id, incident.get("service"),
             incident.get("metric"), fields.get("status"))
    return True


def main() -> None:
    log.info("analyzer started (interval %ss)", POLL_INTERVAL_S)
    while True:
        try:
            while process_one():
                pass
        except Exception:
            log.exception("analysis cycle failed")
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
