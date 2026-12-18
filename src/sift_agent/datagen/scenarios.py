"""The catalogue of scenarios: which incident, when, and with which seed.

A scenario is fully determined by its spec. The same spec always produces
byte-identical log files, which is what makes eval results comparable.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .incidents import INCIDENT_TYPES, Incident

DAY = datetime(2026, 11, 3, tzinfo=UTC)


@dataclass(frozen=True)
class ScenarioSpec:
    scenario_id: str
    incident_type: str
    seed: int
    window_start: datetime = DAY.replace(hour=13, minute=50)
    window_minutes: int = 30
    incident_offset_min: int = 15  # minutes after window_start
    incident_duration_min: int = 10
    question: str | None = None  # defaults to the incident's own question

    def build_incident(self) -> Incident:
        cls = INCIDENT_TYPES[self.incident_type]
        start = self.window_start + timedelta(minutes=self.incident_offset_min)
        return cls(start, self.incident_duration_min)


# Day 1: one scenario per incident type. Day 5 extends this to ~15.
SCENARIOS: list[ScenarioSpec] = [
    ScenarioSpec("slow_dependency_01", "slow_dependency", seed=101),
    ScenarioSpec("bad_deploy_01", "bad_deploy", seed=201),
    ScenarioSpec("pool_exhaustion_01", "pool_exhaustion", seed=301),
    ScenarioSpec("retry_storm_01", "retry_storm", seed=401),
]


def get_scenario(scenario_id: str) -> ScenarioSpec:
    for spec in SCENARIOS:
        if spec.scenario_id == scenario_id:
            return spec
    raise KeyError(f"unknown scenario {scenario_id!r}")
