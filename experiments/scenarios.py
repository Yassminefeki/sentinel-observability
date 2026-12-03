"""Fault-injection / load scenarios for the evaluation."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    target_service: str
    duration_s: int


SCENARIOS = [
    Scenario("baseline", "Normal demo traffic, no fault", "-", 600),
    # TODO: use the demo's feature flags (e.g. latency or error injection) for fault scenarios.
    Scenario("latency-spike", "Injected latency on one service", "TODO", 300),
    Scenario("error-burst", "Injected errors on one service", "TODO", 300),
]


def get(name: str) -> Scenario:
    for s in SCENARIOS:
        if s.name == name:
            return s
    raise KeyError(name)
