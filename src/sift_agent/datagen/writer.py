"""Run a scenario's simulation and write its log files and ground truth.

Line numbers are decided here, and only here: events are sorted by time
within each file, rendered, and counted. The line recorded for an event is
the line its record starts on, the same number Sift reports as `_line`, with
any stack-trace lines after it counted too.
"""

from __future__ import annotations

import json
import random
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .events import SERVICE_FORMATS, Event, fmt_ts, render
from .scenarios import ScenarioSpec
from .simulate import Simulator

GENERATOR_VERSION = 1
HERRING_PREFIX = "herring:"


def generate(spec: ScenarioSpec) -> tuple[dict[str, list[str]], dict[str, Any]]:
    """Return ({filename: lines}, ground_truth) without touching disk."""
    rng = random.Random(spec.seed)  # noqa: S311 - reproducible test data, not crypto
    incident = spec.build_incident()
    sim = Simulator(incident, spec.window_start, spec.window_minutes, rng)
    events = sim.run()

    files: dict[str, list[str]] = {}
    location: dict[int, tuple[str, int]] = {}  # id(event) -> (file, line)
    for service in SERVICE_FORMATS:
        name = f"{service}.log"
        # sorted() is stable, so events with equal timestamps keep emit order.
        ordered = sorted((e for e in events if e.service == service), key=lambda e: e.ts)
        lines: list[str] = []
        for event in ordered:
            location[id(event)] = (name, len(lines) + 1)
            lines.extend(render(event))
        files[name] = lines

    truth = _ground_truth(spec, incident, events, files, location)
    return files, truth


def _ground_truth(spec, incident, events, files, location) -> dict[str, Any]:
    tagged = sorted((e for e in events if e.tag), key=lambda e: e.ts)

    def ref(event: Event) -> dict[str, Any]:
        name, line = location[id(event)]
        return {"file": name, "line": line, "ts": fmt_ts(event.ts), "text": files[name][line - 1]}

    key_evidence = []
    for tag, why in incident.key_tags.items():
        first = next((e for e in tagged if e.tag == tag), None)
        if first is None:
            raise RuntimeError(
                f"{spec.scenario_id}: incident planted no {tag!r} event; "
                "the scenario has no evidence for it"
            )
        key_evidence.append({"tag": tag, "why": why, **ref(first)})

    evidence_lines: dict[str, list[str]] = {}
    red_herrings = []
    for event in tagged:
        name, line = location[id(event)]
        if event.tag.startswith(HERRING_PREFIX):
            red_herrings.append({"tag": event.tag.removeprefix(HERRING_PREFIX), **ref(event)})
        else:
            evidence_lines.setdefault(event.tag, []).append(f"{name}:{line}")

    return {
        "scenario_id": spec.scenario_id,
        "question": spec.question or incident.default_question(),
        "incident_type": incident.incident_type,
        "root_cause": asdict(incident.root_cause()),
        "incident_window": {"start": fmt_ts(incident.start), "end": fmt_ts(incident.end)},
        "key_evidence": key_evidence,
        "evidence_lines": evidence_lines,
        "red_herrings": red_herrings,
        "files": {
            name: {"format": SERVICE_FORMATS[name.removesuffix(".log")], "lines": len(lines)}
            for name, lines in files.items()
        },
        "generator": {"version": GENERATOR_VERSION, "seed": spec.seed},
    }


def write_scenario(spec: ScenarioSpec, out_root: Path) -> dict[str, Any]:
    files, truth = generate(spec)
    out = out_root / spec.scenario_id
    out.mkdir(parents=True, exist_ok=True)
    for name, lines in files.items():
        (out / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "ground_truth.json").write_text(json.dumps(truth, indent=2) + "\n", encoding="utf-8")
    return truth
