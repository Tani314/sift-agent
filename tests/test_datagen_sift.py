"""Check the ground truth against what the real Sift binary reports.

If the generator's idea of a line number and Sift's `_line` ever disagree,
every evidence check built on top of them would be wrong, so this is tested
against the actual binary rather than assumed.
"""

import dataclasses
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from sift_agent.datagen.scenarios import SCENARIOS
from sift_agent.datagen.writer import write_scenario


def _find_sift() -> str | None:
    if os.environ.get("SIFT_BIN"):
        return os.environ["SIFT_BIN"]
    if found := shutil.which("sift"):
        return found
    gopath_bin = Path.home() / "go" / "bin" / "sift"
    return str(gopath_bin) if gopath_bin.exists() else None


SIFT = _find_sift()
pytestmark = [pytest.mark.sift, pytest.mark.skipif(SIFT is None, reason="sift binary not found")]

FAST = dict(window_minutes=12, incident_offset_min=4, incident_duration_min=5)


def sift_json(query: str, *files: Path) -> list[dict]:
    proc = subprocess.run(
        [SIFT, query, "--json", "--meta", *map(str, files)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode in (0, 1), proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines()]


@pytest.fixture(scope="module", params=SCENARIOS, ids=lambda s: s.scenario_id)
def scenario(request, tmp_path_factory):
    spec = dataclasses.replace(request.param, **FAST)
    root = tmp_path_factory.mktemp("scenarios")
    truth = write_scenario(spec, root)
    return root / spec.scenario_id, truth


def test_sift_reports_key_evidence_at_the_recorded_line(scenario):
    out, truth = scenario
    for item in truth["key_evidence"]:
        # Query by exact timestamp (compared as a time) and match on line number.
        hits = sift_json(f"ts>={item['ts']} and ts<={item['ts']}", out / item["file"])
        assert any(
            h["_line"] == item["line"] and h["_source"].endswith(item["file"]) for h in hits
        ), (item, hits)


def test_sift_sees_every_record_exactly_once(scenario):
    out, truth = scenario
    for name, meta in truth["files"].items():
        hits = sift_json("level=~.", out / name)
        lines = (out / name).read_text().splitlines()
        continuation = sum(len(h.get("_continuation", [])) for h in hits)
        # Every physical line is either a record Sift parsed or attached to one.
        assert len(hits) + continuation == meta["lines"] == len(lines), name
