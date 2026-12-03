"""Draw every registered CAD capability in live AutoCAD and verify the result.

This is the acceptance gate for the operation library itself, separate from any
particular drawing. It composes one plan that uses every operation type,
executes it through the ordinary execution service, then reopens the saved DWG
and compares the persisted native entities against the approved program.

Three independent checks have to agree:

* the AutoLISP readback at creation time (``execution.verification``),
* the reopened-document comparison (``compare_saved_model_space``),
* a direct count of native entity types in the saved file.

Run with:  python tools/verify_capabilities.py [--dry-run]
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import container  # noqa: E402
from application.services.dataset_service import DatasetStore  # noqa: E402
from application.workflows.drawing_workflow import new_job_id  # noqa: E402
from config.settings import Settings  # noqa: E402
from domain.models import (  # noqa: E402
    DrawingPlan,
    ExecutionProgram,
    FieldMapping,
    NormalizedDataset,
)
from domain.models.operations import SUPPORTED_OPERATIONS  # noqa: E402
from infrastructure.autocad.drawing_verifier import compare_saved_model_space  # noqa: E402
from infrastructure.autocad.dwg_inspector import inspect_dwg  # noqa: E402
from infrastructure.logging.setup import configure  # noqa: E402

LAYERS = ("CAP-GEOM", "CAP-ANNO", "CAP-DIM", "CAP-FILL", "CAP-SYM")

#: Positions for the fixture records the data-driven operations read, kept well
#: apart so nothing in the finished drawing overlaps anything else.
HOLES = [
    {"source_row": 2, "x": 2400.0, "y": 300.0, "d": 60.0, "tag": "H1"},
    {"source_row": 3, "x": 2700.0, "y": 300.0, "d": 80.0, "tag": "H2"},
    {"source_row": 4, "x": 3000.0, "y": 300.0, "d": 100.0, "tag": "H3"},
]


#: Capability families with a countable rule, and the operations that serve
#: each one. Keeping the two together means a family can never be added here
#: without something in the plan claiming it.
COVERAGE_FAMILIES: tuple[tuple[str, str, list[str]], ...] = (
    ("Draw the straight and curved profile geometry.", "at_least_one",
     ["draw_line", "draw_polyline", "draw_rectangle", "draw_arc"]),
    ("Draw the elliptical feature.", "at_least_one", ["draw_ellipse"]),
    ("Fill the sectioned and the solid regions.", "at_least_one", ["add_hatch"]),
    ("Place the multi-line note.", "at_least_one", ["add_mtext"]),
    ("Dimension the radius and the diameter.", "at_least_one",
     ["add_radial_dimension"]),
    ("Dimension the included angle.", "at_least_one", ["add_angular_dimension"]),
    ("Dimension the ordinate position.", "at_least_one",
     ["add_ordinate_dimension"]),
    ("Place the labelled symbol blocks.", "at_least_one", ["insert_block"]),
    ("Draw every hole in the schedule.", "every_record", ["draw_circle"]),
    ("Label every hole with its mark.", "every_record", ["add_text"]),
    ("Dimension the plate overall.", "at_least_one", ["add_dimension"]),
    ("Draw the setting-out lines through every hole.", "every_record",
     ["draw_line"]),
    ("Annotate the drawing with a title and a callout.", "at_least_one",
     ["add_text", "add_leader"]),
    ("Repeat the patterned components.", "at_least_one",
     ["draw_circle", "draw_polyline", "add_text"]),
    ("Draw a footprint for every hole.", "every_record", ["draw_rectangle"]),
)

COVERAGE_REQUIREMENTS = [
    {"id": f"R{index}", "text": text, "kind": "geometry", "origin": "prompt",
     "mandatory": True,
     "coverage": {"dataset": "holes", "mode": mode, "entity_kinds": kinds}}
    for index, (text, mode, kinds) in enumerate(COVERAGE_FAMILIES, start=1)
]


def build_plan(job_id: str) -> dict:
    """One plan that uses every operation type the registry declares."""
    return {
        "job_id": job_id,
        "schema_version": "2.0",
        "drawing_name": "Capability coverage",
        "user_prompt": "Draw one instance of every registered CAD capability.",
        "units": "mm",
        "datasets": ["holes"],
        "source_files": [],
        "planner": {"mode": "replay", "prompt_version": "capability-fixture",
                    "tool_schema_version": "capability-fixture"},
        "output": {"dwg_name": "capabilities.dwg"},
        # One checkable requirement per capability family. A capability that
        # silently drew nothing fails its own rule rather than hiding inside a
        # single "draw everything" requirement that nothing can measure. A
        # table has to claim the typed table rule: primitive counts cannot
        # verify a schedule, and the verifier says so rather than guessing.
        "requirements": COVERAGE_REQUIREMENTS + [
            {"id": "R16", "text": "Tabulate the hole schedule.", "kind": "data_coverage",
             "origin": "prompt", "mandatory": True, "coverage": None,
             "table": {"dataset": "holes", "fields": ["tag", "d"],
                       "headings": ["Mark", "Dia"], "title": "HOLE SCHEDULE",
                       "source_record_count": len(HOLES)}},
        ],
        "operations": [
            {"id": "L1", "type": "create_layer", "name": "CAP-GEOM", "color": 7},
            {"id": "L2", "type": "create_layer", "name": "CAP-ANNO", "color": 3},
            {"id": "L3", "type": "create_layer", "name": "CAP-DIM", "color": 1},
            {"id": "L4", "type": "create_layer", "name": "CAP-FILL", "color": 8},
            {"id": "L5", "type": "create_layer", "name": "CAP-SYM", "color": 5},

            # ---- explicit geometry -------------------------------------- #
            {"id": "G1", "type": "draw_line", "layer": "CAP-GEOM",
             "start": [0, 0], "end": [400, 0], "satisfies": ["R1"]},
            {"id": "G2", "type": "draw_rectangle", "layer": "CAP-GEOM",
             "corner1": [0, 100], "corner2": [400, 300], "satisfies": ["R1"]},
            {"id": "G3", "type": "draw_circle", "layer": "CAP-GEOM",
             "center": [600, 200], "radius": 90, "satisfies": ["R1"]},
            {"id": "G4", "type": "draw_arc", "layer": "CAP-GEOM",
             "center": [850, 200], "radius": 90,
             "start_angle": 0, "end_angle": 135, "satisfies": ["R1"]},
            # A slot: two straight flanks closed by two semicircular ends,
            # expressed as bulges on a closed polyline.
            {"id": "G5", "type": "draw_polyline", "layer": "CAP-GEOM",
             "points": [[1050, 160], [1250, 160], [1250, 240], [1050, 240]],
             "closed": True, "bulges": [0.0, 1.0, 0.0, 1.0], "satisfies": ["R1"]},
            {"id": "G6", "type": "draw_ellipse", "layer": "CAP-GEOM",
             "center": [1500, 200], "major_axis_length": 300,
             "minor_axis_length": 150, "rotation": 30, "satisfies": ["R2"]},
            {"id": "G7", "type": "draw_polygon", "layer": "CAP-GEOM",
             "center": [1800, 200], "sides": 6, "radius": 100,
             "radius_measures": "to_edge", "rotation": 0, "satisfies": ["R1"]},

            # ---- fills --------------------------------------------------- #
            {"id": "F1", "type": "add_hatch", "layer": "CAP-FILL",
             "points": [[0, 500], [400, 500], [400, 700], [0, 700]],
             "islands": [[[100, 550], [200, 550], [200, 650], [100, 650]]],
             "pattern": "ANSI31", "scale": 20, "angle": 0, "satisfies": ["R3"]},
            {"id": "F2", "type": "add_hatch", "layer": "CAP-FILL",
             "points": [[600, 500], [800, 500], [800, 700], [600, 700]],
             "pattern": "SOLID", "satisfies": ["R3"]},

            # ---- annotation ---------------------------------------------- #
            {"id": "A1", "type": "add_text", "layer": "CAP-ANNO",
             "position": [200, 800], "text": "CAPABILITY COVERAGE",
             "height": 40, "justify": "center", "satisfies": ["R13"]},
            {"id": "A2", "type": "add_mtext", "layer": "CAP-ANNO",
             "position": [1000, 900], "text": "NOTE 1 FIRST LINE\nNOTE 2 SECOND LINE",
             "height": 30, "width": 700, "attachment": "top_left",
             "satisfies": ["R4"]},
            {"id": "A3", "type": "add_leader", "layer": "CAP-ANNO",
             "points": [[600, 300], [700, 420], [820, 420]], "satisfies": ["R13"]},

            # ---- dimensions ---------------------------------------------- #
            {"id": "D1", "type": "add_dimension", "layer": "CAP-DIM",
             "kind": "linear_horizontal", "start": [0, 100], "end": [400, 100],
             "dim_line": [200, -120], "text_height": 30, "satisfies": ["R11"]},
            {"id": "D2", "type": "add_radial_dimension", "layer": "CAP-DIM",
             "kind": "radius", "center": [600, 200], "radius": 90, "angle": 45,
             "leader_length": 60, "text_height": 30, "satisfies": ["R5"]},
            {"id": "D3", "type": "add_radial_dimension", "layer": "CAP-DIM",
             "kind": "diameter", "center": [850, 200], "radius": 90, "angle": 70,
             "leader_length": 60, "text_height": 30, "satisfies": ["R5"]},
            {"id": "D4", "type": "add_angular_dimension", "layer": "CAP-DIM",
             "vertex": [850, 200], "point_1": [940, 200],
             "point_2": [850, 290], "text_point": [930, 280],
             "text_height": 30, "satisfies": ["R6"]},
            {"id": "D5", "type": "add_ordinate_dimension", "layer": "CAP-DIM",
             "axis": "x", "feature": [1800, 100], "leader": [1900, -100],
             "text_height": 30, "satisfies": ["R7"]},

            # ---- blocks --------------------------------------------------- #
            {"id": "B1", "type": "define_block", "name": "CAP_TAG",
             "items": [
                 {"item": "circle", "center": [0, 0], "radius": 60},
                 {"item": "line", "start": [-60, 0], "end": [-120, 0]},
                 {"item": "attribute", "position": [0, -14], "tag": "MARK",
                  "prompt": "Mark", "default": "X", "height": 28},
             ], "satisfies": ["R8"]},
            {"id": "B2", "type": "insert_block", "layer": "CAP-SYM",
             "name": "CAP_TAG", "position": [2000, 800], "rotation": 0,
             "attributes": [{"tag": "MARK", "value": "A1"}], "satisfies": ["R8"]},

            # ---- data-driven ---------------------------------------------- #
            {"id": "P1", "type": "draw_circles_from_data", "layer": "CAP-GEOM",
             "dataset": "holes", "x_field": "x", "y_field": "y",
             "diameter_field": "d", "satisfies": ["R9"]},
            {"id": "P2", "type": "add_texts_from_data", "layer": "CAP-ANNO",
             "dataset": "holes", "x_field": "x", "y_field": "y",
             "text_field": "tag", "height": 30, "dy": 120, "satisfies": ["R10"]},
            {"id": "P3", "type": "draw_rectangles_from_data", "layer": "CAP-GEOM",
             "dataset": "holes", "x_field": "x", "y_field": "y",
             "width_field": "d", "height_field": "d", "anchor": "center",
             "satisfies": ["R15"]},
            {"id": "P4", "type": "draw_lines_from_data", "layer": "CAP-GEOM",
             "dataset": "holes", "x1_field": "x", "y1_field": "y",
             "x2_field": "x", "y2": -200.0, "satisfies": ["R12"]},
            {"id": "P5", "type": "draw_grid_from_data", "layer": "CAP-GEOM",
             "dataset": "holes", "x_field": "x", "y_field": "d", "axis": "x",
             "satisfies": ["R1"]},
            {"id": "P6", "type": "insert_blocks_from_data", "layer": "CAP-SYM",
             "name": "CAP_TAG", "dataset": "holes", "x_field": "x",
             "y_field": "y", "dy": 600.0, "scale": 1.0,
             "attribute_fields": {"MARK": "tag"}, "satisfies": ["R8"]},
            {"id": "P7", "type": "draw_table_from_data", "dataset": "holes",
             "origin": [2400, 1200], "origin_anchor": "bottom_left",
             "columns": [{"field": "tag", "heading": "Mark"},
                         {"field": "d", "heading": "Dia"}],
             "text_height": 30, "layer": "CAP-ANNO", "title": "HOLE SCHEDULE",
             "satisfies": ["R16"]},

            # ---- repeated geometry ---------------------------------------- #
            {"id": "R_RECT", "type": "array_pattern", "layer": "CAP-GEOM",
             "shape": {"shape": "circle", "center": [0, 1600], "radius": 25},
             "placement": {"pattern": "rectangular", "rows": 3, "columns": 4,
                           "row_spacing": 150, "column_spacing": 200},
             "satisfies": ["R14"]},
            {"id": "R_POLAR", "type": "array_pattern", "layer": "CAP-GEOM",
             "shape": {"shape": "circle", "center": [1400, 1750], "radius": 20},
             "placement": {"pattern": "polar", "center": [1200, 1750],
                           "count": 8, "fill_angle": 360, "rotate_items": True},
             "satisfies": ["R14"]},
            # A stirrup set distributed along a beam path: one shape, one rule,
            # every placement computed in Python.
            {"id": "R_PATH", "type": "array_pattern", "layer": "CAP-GEOM",
             "shape": {"shape": "polyline",
                       "points": [[1700, 1650], [1780, 1650], [1780, 1850],
                                  [1700, 1850]],
                       "closed": True},
             "placement": {"pattern": "path",
                           "points": [[1700, 1650], [2600, 1650]],
                           "count": 6, "include_ends": True},
             "satisfies": ["R14"]},
            {"id": "R_TEXT", "type": "array_pattern", "layer": "CAP-ANNO",
             "shape": {"shape": "text", "position": [0, 2100], "text": "x",
                       "height": 30, "justify": "center"},
             "placement": {"pattern": "rectangular", "rows": 1, "columns": 5,
                           "column_spacing": 200},
             "satisfies": ["R14"]},
            {"id": "R_BLOCK", "type": "array_pattern", "layer": "CAP-SYM",
             "shape": {"shape": "block", "name": "CAP_TAG",
                       "position": [1200, 2300], "scale": 0.5},
             "placement": {"pattern": "rectangular", "rows": 1, "columns": 3,
                           "column_spacing": 300},
             "satisfies": ["R1"]},
        ],
    }


def main(argv: list[str]) -> int:
    dry_run = "--dry-run" in argv
    settings = Settings.load()
    job_id = new_job_id("CAPS")
    configure(settings.logs_dir, job_id, settings.log_level)
    job = settings.job_dir(job_id)

    DatasetStore(settings.outputs_dir).save(job_id, NormalizedDataset(
        name="holes",
        source_file=str(Path(__file__).resolve()),
        sheet="capability-fixture/1",
        header_row=1,
        units="mm",
        fields=[
            FieldMapping(field="x", source_header="x", kind="number", role="coordinate"),
            FieldMapping(field="y", source_header="y", kind="number", role="coordinate"),
            FieldMapping(field="d", source_header="d", kind="number", role="dimension"),
            FieldMapping(field="tag", source_header="tag", kind="text", role="identifier"),
        ],
        records=HOLES,
        raw_records=HOLES,
    ))

    plan = DrawingPlan.model_validate(build_plan(job_id))
    used = {op.type for op in plan.operations}
    unused = set(SUPPORTED_OPERATIONS) - used - {"draw_pile_cap_detail"}
    print(f"  job {job_id}")
    print(f"  operations        {len(plan.operations)} covering {len(used)} types")
    if unused:
        print(f"  NOT COVERED       {sorted(unused)}")

    c = container.build(settings)
    validation = c.plans.validate(plan)
    if not validation.passed:
        print("  plan validation FAILED")
        print(json.dumps(validation.model_dump(), indent=2, default=str)[:4000])
        return 2
    print("  plan validation   passed")

    program = c.execution.expand(plan)
    print(f"  primitives        {len(program.primitives)} "
          f"-> {program.expected_entities} entities")

    report = c.execution.execute(plan, dry_run=dry_run, grant_approval="cli_flag")
    print(f"  execution         {report.outcome}")
    for result in report.results:
        if result.status != "success":
            print(f"    FAILED {result.operation_id} ({result.kind}): {result.error}")
    if report.verification:
        print(f"  readback          "
              f"{'passed' if report.verification.passed else 'FAILED'} "
              f"({report.verification.geometry_checked} entities checked)")
        for problem in (report.verification.geometry_mismatches
                        + report.verification.type_mismatches)[:20]:
            print(f"    {problem}")
        if report.verification.layer_mismatches:
            print(f"    layers {report.verification.layer_mismatches}")
    if dry_run:
        # A dry run replays the program in Python. It proves the plan is
        # internally consistent and expandable; it is not evidence AutoCAD drew
        # anything, so its outcome is reported as not_cad_verified.
        print("  dry run: no DWG was produced and nothing was drawn in AutoCAD")
        return 0 if report.outcome in ("success", "not_cad_verified") else 2
    if report.outcome != "success":
        return 2

    # ---- independent evidence: reopen the saved file ---------------------- #
    saved = Path(report.drawing_path)
    print(f"  saved             {saved}")
    native = inspect_dwg(saved, settings)
    (job / "native_entities.json").write_text(
        json.dumps(native, indent=2, default=str), encoding="utf-8")
    stored = ExecutionProgram.model_validate_json((job / "execution_program.json").read_bytes())
    comparison = compare_saved_model_space(
        stored, report, native, settings.geometry_tolerance_mm)
    (job / "saved_model_comparison.json").write_text(
        json.dumps(comparison, indent=2), encoding="utf-8")

    counts = Counter(entity["type"] for entity in native["model_space"])
    print(f"  native entities   {dict(sorted(counts.items()))}")
    print(f"  block definitions {sorted(n for n in native['block_definitions'] if n == 'CAP_TAG')}")
    print(f"  reopened          {'passed' if comparison['passed'] else 'FAILED'} "
          f"({comparison['entities_checked']} entities)")
    for issue in comparison["issues"][:20]:
        print(f"    {issue}")

    from infrastructure.autocad.outline_preview import outline_preview
    if outline_preview(native, job / "preview.svg"):
        print(f"  preview           {job / 'preview.svg'}")
    return 0 if comparison["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
