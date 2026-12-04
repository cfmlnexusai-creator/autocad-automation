"""Draw a hatch whose islands are named operations, and check it natively.

The islands of an array are computed during expansion, so the only way to see
whether they reach AutoCAD is to draw one and ask AutoCAD what area it filled.

    python tools/verify_hatch_islands.py

No AI: the plan is built here so the CAD path is what is being tested.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from application.services.execution_service import ExecutionService  # noqa: E402
from application.services.plan_service import PlanService  # noqa: E402
from application.workflows.drawing_workflow import new_job_id  # noqa: E402
from config.settings import VERSIONS, Settings  # noqa: E402
from domain.models import (  # noqa: E402
    DrawingPlan,
    PlannerInfo,
    PlanOutput,
    Requirement,
)
from domain.operations import expand_plan  # noqa: E402
from domain.validators.hatch_voids import check_hatch_voids  # noqa: E402
from infrastructure.autocad.dwg_inspector import inspect_dwg  # noqa: E402

PLATE = [[-200.0, -120.0], [200.0, -120.0], [200.0, 120.0], [-200.0, 120.0]]
BOSS_RADIUS = 40.0
BOSS_SIDES = 6
HOLE_RADIUS = 13.0
PITCH_RADIUS = 80.0
HOLES = 6


def build(settings: Settings) -> DrawingPlan:
    return DrawingPlan(
        job_id=new_job_id("HATCH"),
        drawing_name="Hatch islands from named operations",
        units="mm",
        standards_version=VERSIONS["standards"],
        user_prompt="Deterministic hatch island fixture (tools/verify_hatch_islands.py).",
        requirements=[
            # No dataset drives this fixture, so there is nothing to count
            # against. The hatch itself is checked natively below, which is
            # the point of the fixture.
            Requirement(
                id="R1",
                text="The sectioned plate is hatched clear of the boss and every hole",
                kind="geometry",
                mandatory=False,
            ),
        ],
        operations=[
            {"id": "L1", "type": "create_layer", "name": "PLATE", "color": 7},
            {"id": "L2", "type": "create_layer", "name": "BOSS", "color": 3},
            {"id": "L3", "type": "create_layer", "name": "HOLES", "color": 1},
            {"id": "L4", "type": "create_layer", "name": "SECTION", "color": 8},
            {"id": "OUTLINE", "type": "draw_polyline", "layer": "PLATE",
             "points": PLATE, "closed": True, "satisfies": ["R1"]},
            {"id": "BOSS", "type": "draw_polygon", "layer": "BOSS",
             "center": [0.0, 0.0], "sides": BOSS_SIDES, "radius": BOSS_RADIUS,
             "rotation": 0.0, "satisfies": ["R1"]},
            # The engine places these. Their coordinates are not in the plan,
            # which is exactly why island_operations has to exist.
            {"id": "HOLES", "type": "array_pattern", "layer": "HOLES",
             "shape": {"shape": "circle", "center": [PITCH_RADIUS, 0.0],
                       "radius": HOLE_RADIUS},
             "placement": {"pattern": "polar", "center": [0.0, 0.0], "count": HOLES,
                           "fill_angle": 360.0, "rotate_items": False},
             "satisfies": ["R1"]},
            {"id": "SECTION", "type": "add_hatch", "layer": "SECTION",
             "points": PLATE, "island_operations": ["BOSS", "HOLES"],
             "pattern": "ANSI31", "scale": 4.0, "satisfies": ["R1"]},
        ],
        planner=PlannerInfo(mode="replay", prompt_version="deterministic-tool",
                            tool_schema_version=VERSIONS["tool_schema"]),
        output=PlanOutput(dwg_name="hatch-islands.dwg"),
    )


def main() -> int:
    settings = Settings.load()
    plan = build(settings)
    PlanService(settings).save(plan)
    service = ExecutionService(settings)

    program = expand_plan(plan, {})
    hatch = next(p for p in program.primitives if p.kind == "add_hatch")
    derivation = hatch.derivation
    print(f"  islands resolved from operations : {derivation['islands_from_operations']}")
    print(f"  named operations                 : {derivation['island_operations']}")
    print(f"  predicted filled area            : {derivation['expected_area']:.3f}")

    voids = check_hatch_voids(plan, program)
    print(f"  undeclared voids                 : {len(voids)}")
    if voids:
        print("  the fixture itself is wrong; not drawing it")
        return 1

    report = service.execute(plan, grant_approval="cli_flag")
    print(f"  outcome                          : {report.outcome}")
    print(f"  entities                         : {report.entities_created}")
    print(f"  CAD geometry verified            : {report.cad_verified}")
    if not report.drawing_path:
        return 1

    # Independent native read: ask AutoCAD what it actually filled.
    native = inspect_dwg(Path(report.drawing_path), settings)
    hatches = [e for e in native["model_space"] if e["type"] == "AcDbHatch"]
    print(f"  hatches in the saved drawing     : {len(hatches)}")
    if len(hatches) != 1:
        return 1

    measured = hatches[0]["geometry"].get("Area")
    loops = hatches[0]["geometry"].get("NumberOfLoops")
    gross = 400.0 * 240.0
    boss = 0.5 * BOSS_SIDES * BOSS_RADIUS ** 2 * math.sin(2 * math.pi / BOSS_SIDES)
    holes = HOLES * math.pi * HOLE_RADIUS ** 2
    print(f"  loops reported by AutoCAD        : {loops}  (1 boundary + {HOLES + 1} islands)")
    print(f"  area AutoCAD measured            : {measured:.3f}")
    print(f"  plate area without the voids     : {gross:.3f}")
    print(f"  true solid area (circles exact)  : {gross - boss - holes:.3f}")
    print(f"  the fill is {gross - measured:.1f} smaller than the plate, so the "
          "voids are genuinely open")
    return 0 if measured < gross and loops == HOLES + 2 else 1


if __name__ == "__main__":
    raise SystemExit(main())
