"""Incident analyzer: evidence -> LLM report -> proposed actions."""

from __future__ import annotations

import time
from typing import Any

from analysis import actions, evidence_builder, llm_client
from common.config import setup_logging

log = setup_logging("analyzer")
POLL_INTERVAL_S = 20


def fetch_open_incidents() -> list[dict[str, Any]]:
    # TODO: query MongoDB for incidents with status "open" and mark them "analyzing".
    return []


def analyze(incident: dict[str, Any]) -> dict[str, Any]:
    evidence = evidence_builder.build_evidence(incident)
    report = llm_client.generate(evidence_builder.evidence_to_prompt(evidence))
    proposed = actions.propose_actions(incident, report)
    # TODO: persist report and actions on the incident document.
    log.info("analyzed incident for %s: %d action(s)", incident.get("service"), len(proposed))
    return {"report": report, "actions": proposed}


def main() -> None:
    log.info("analyzer started (interval %ss)", POLL_INTERVAL_S)
    while True:
        try:
            for incident in fetch_open_incidents():
                analyze(incident)
        except Exception:
            log.exception("analysis cycle failed")
        time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
