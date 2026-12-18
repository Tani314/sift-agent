"""Properties every generated scenario must have, checked without Sift."""

import dataclasses
import json
from datetime import datetime

import pytest

from sift_agent.datagen.events import SERVICE_FORMATS
from sift_agent.datagen.incidents import INCIDENT_TYPES
from sift_agent.datagen.scenarios import SCENARIOS, ScenarioSpec
from sift_agent.datagen.writer import generate, write_scenario

# Smaller windows keep the tests fast; incident timing scales with them.
FAST = dict(window_minutes=12, incident_offset_min=4, incident_duration_min=5)


@pytest.fixture(scope="module", params=SCENARIOS, ids=lambda s: s.scenario_id)
def generated(request):
    spec = dataclasses.replace(request.param, **FAST)
    return spec, *generate(spec)


def _is_record(line: str, fmt: str) -> bool:
    return line.startswith("{") if fmt == "json" else line.startswith("ts=")


def test_same_seed_gives_identical_output():
    spec = dataclasses.replace(SCENARIOS[0], **FAST)
    assert generate(spec) == generate(spec)


def test_different_seed_gives_different_output():
    spec = dataclasses.replace(SCENARIOS[0], **FAST)
    other = dataclasses.replace(spec, seed=spec.seed + 1)
    assert generate(spec)[0] != generate(other)[0]


def test_every_service_gets_a_file_in_its_format(generated):
    _, files, truth = generated
    assert set(files) == {f"{s}.log" for s in SERVICE_FORMATS}
    for name, lines in files.items():
        fmt = SERVICE_FORMATS[name.removesuffix(".log")]
        assert truth["files"][name] == {"format": fmt, "lines": len(lines)}
        assert _is_record(lines[0], fmt)
        if fmt == "json":
            for line in lines:
                if _is_record(line, fmt):
                    json.loads(line)


def test_records_are_in_time_order_within_each_file(generated):
    _, files, _ = generated
    for name, lines in files.items():
        fmt = SERVICE_FORMATS[name.removesuffix(".log")]
        stamps = [
            line.split('"', 4)[3] if fmt == "json" else line[3:27]
            for line in lines
            if _is_record(line, fmt)
        ]
        parsed = [datetime.fromisoformat(s) for s in stamps]
        assert parsed == sorted(parsed), name


def test_key_evidence_points_at_the_exact_line(generated):
    spec, files, truth = generated
    incident_cls = INCIDENT_TYPES[spec.incident_type]
    assert [k["tag"] for k in truth["key_evidence"]] == list(incident_cls.key_tags)
    for item in truth["key_evidence"]:
        assert files[item["file"]][item["line"] - 1] == item["text"]
        assert item["ts"] in item["text"]


def test_every_evidence_line_is_a_record_start(generated):
    _, files, truth = generated
    for refs in truth["evidence_lines"].values():
        assert refs
        for ref in refs:
            name, line = ref.rsplit(":", 1)
            fmt = SERVICE_FORMATS[name.removesuffix(".log")]
            assert _is_record(files[name][int(line) - 1], fmt), ref


def test_red_herrings_are_recorded_separately(generated):
    _, _, truth = generated
    assert truth["red_herrings"], "each incident plants at least one red herring"
    herring_tags = {h["tag"] for h in truth["red_herrings"]}
    assert herring_tags.isdisjoint(truth["evidence_lines"])


def test_key_evidence_is_inside_or_just_before_the_window(generated):
    _, _, truth = generated
    start = datetime.fromisoformat(truth["incident_window"]["start"])
    end = datetime.fromisoformat(truth["incident_window"]["end"])
    for item in truth["key_evidence"]:
        ts = datetime.fromisoformat(item["ts"])
        assert (start - ts).total_seconds() <= 10, item["tag"]
        assert ts <= end, item["tag"]


@pytest.mark.parametrize("incident_type", sorted(INCIDENT_TYPES))
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_key_evidence_is_planted_for_any_seed(incident_type, seed):
    # generate() raises if an incident fails to plant one of its key tags.
    generate(ScenarioSpec("t", incident_type, seed=seed, **FAST))


def test_write_scenario_writes_logs_and_ground_truth(tmp_path):
    spec = dataclasses.replace(SCENARIOS[1], **FAST)
    truth = write_scenario(spec, tmp_path)
    out = tmp_path / spec.scenario_id
    assert json.loads((out / "ground_truth.json").read_text()) == truth
    for name, meta in truth["files"].items():
        assert len((out / name).read_text().splitlines()) == meta["lines"]
