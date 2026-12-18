"""Generate synthetic incident scenarios.

uv run sift-agent-gen --out data/generated
uv run sift-agent-gen --out data/generated --only bad_deploy_01
"""

from __future__ import annotations

import argparse
from pathlib import Path

from .scenarios import SCENARIOS, get_scenario
from .writer import write_scenario


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sift-agent-gen", description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=Path("data/generated"))
    parser.add_argument(
        "--only",
        action="append",
        metavar="SCENARIO_ID",
        help="generate only this scenario (repeatable)",
    )
    args = parser.parse_args(argv)

    specs = [get_scenario(s) for s in args.only] if args.only else SCENARIOS
    for spec in specs:
        truth = write_scenario(spec, args.out)
        total = sum(f["lines"] for f in truth["files"].values())
        print(
            f"{spec.scenario_id:<22} {truth['incident_type']:<16} {total:>6} lines  "
            f"-> {args.out / spec.scenario_id}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
