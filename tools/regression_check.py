"""Deterministic regression checks. No AI, no AutoCAD, no test framework.

    python tools/regression_check.py

Covers the behaviour that is expensive to get wrong and cheap to check: the
table engine, source-value preservation, dataset field validation, requirement
verification and approval integrity. Everything here runs offline in a second,
so it can be run on every change without spending an API request.

Exit code 0 means every check passed.
"""

from __future__ import annotations

import json
import argparse
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from pydantic import TypeAdapter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from application.services.dataset_service import DatasetStore  # noqa: E402
from application.services.execution_service import ExecutionService  # noqa: E402
from application.services.plan_service import PlanService  # noqa: E402
from config.settings import Settings  # noqa: E402
from domain.exceptions import (  # noqa: E402
    ApprovalRejectedError, DrawingValidationError, PlanExpansionError,
)
from domain.models import (  # noqa: E402
    CoverageSpec,
    DrawingPlan,
    FieldMapping,
    NormalizedDataset,
    PlannerInfo,
    PlanOutput,
    Requirement,
)
from domain.operations import expand_plan  # noqa: E402
from domain.tables import build_table_layout, format_cell  # noqa: E402
from domain.transformations import Transformation, transform_dataset  # noqa: E402
from domain.validators import validate_plan, verify_requirements  # noqa: E402
from domain.validators.requirements import verify_table_integrity  # noqa: E402

PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    (PASSED if condition else FAILED).append(label if condition else (label, detail))
    print(f"  {'ok  ' if condition else 'FAIL'} {label}" + (f"  -- {detail}" if not condition else ""))


def section(name: str) -> None:
    print(f"\n{name}")
    print("-" * len(name))


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #

SETTINGS = Settings.load()
JOB = "REGRESSION-CHECK"

BAR_FIELDS = [
    FieldMapping(field="mark", source_header="bar_mark", kind="text", role="identifier"),
    FieldMapping(field="designation", source_header="bar_designation", kind="text"),
    FieldMapping(field="total_bars", source_header="total_bars", kind="number"),
]
BAR_RECORDS = [
    {"source_row": 2, "mark": "04", "designation": "T20", "total_bars": 48.0},
    {"source_row": 3, "mark": "05", "designation": "T20", "total_bars": 87.0},
    {"source_row": 4, "mark": "23", "designation": "T16", "total_bars": 2187.0},
]
BARS = NormalizedDataset(
    name="bars", source_file="fixture.json", sheet="bars", header_row=1,
    fields=BAR_FIELDS, records=BAR_RECORDS,
)

COLUMNS = [
    {"field": "mark", "heading": "MARK", "width": 120, "align": "center"},
    {"field": "designation", "heading": "DESIGNATION", "width": 180, "align": "center"},
    {"field": "total_bars", "heading": "TOTAL", "width": 140, "align": "right"},
]


def table_plan(job_id=JOB, **overrides) -> DrawingPlan:
    table = {
        "id": "T1", "type": "draw_table_from_data", "dataset": "bars",
        "origin": [0, 0], "columns": COLUMNS, "row_height": 40,
        "header_height": 50, "text_height": 12, "cell_padding": 8,
        "layer": "TBL", "layer_text": "TXT",
        "title": "SCHEDULE", "subtitle": "FOR REVIEW",
        "satisfies": ["R1"],
    }
    table.update(overrides)
    return DrawingPlan(
        job_id=job_id, drawing_name="Regression", datasets=["bars"],
        planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
        output=PlanOutput(dwg_name="r.dwg"),
        requirements=[
            Requirement(id="R1", text="every record appears", kind="data_coverage",
                        coverage=CoverageSpec(dataset="bars", mode="every_record",
                                              entity_kinds=["add_text"])),
        ],
        operations=[
            {"id": "L1", "type": "create_layer", "name": "TBL", "color": 7},
            {"id": "L2", "type": "create_layer", "name": "TXT", "color": 2},
            table,
        ],
    )


# --------------------------------------------------------------------------- #
section("1. Table layout is deterministic")
# --------------------------------------------------------------------------- #

layout_a = build_table_layout(
    origin=(0, 0), columns=COLUMNS, records=BAR_RECORDS, row_height=40,
    header_height=50, text_height=12, cell_padding=8, title="T", subtitle="S",
)
layout_b = build_table_layout(
    origin=(0, 0), columns=COLUMNS, records=BAR_RECORDS, row_height=40,
    header_height=50, text_height=12, cell_padding=8, title="T", subtitle="S",
)
check("same inputs give identical geometry",
      [(t.text, t.x, t.y) for t in layout_a.texts] == [(t.text, t.x, t.y) for t in layout_b.texts])
check("table width is the sum of its columns", layout_a.width == 440,
      f"got {layout_a.width}")
check("first record is the top row",
      layout_a.texts[len(COLUMNS)].y > layout_a.texts[-3].y)
check("rows do not overlap",
      len({round(t.y, 6) for t in layout_a.texts if t.kind == "cell"}) == len(BAR_RECORDS))

# --------------------------------------------------------------------------- #
section("2. Source values are preserved exactly")
# --------------------------------------------------------------------------- #

check("leading zeros survive formatting", format_cell("04") == "04")
check("an integral float loses its .0", format_cell(48.0) == "48")
check("a real decimal keeps its value", format_cell(2.47) == "2.47")
check("None renders as empty, not as 'None'", format_cell(None) == "")

program = expand_plan(table_plan(), {"bars": BARS})
cells = {(p.derivation["row_index"], p.derivation["field"]): p.params["text"]
         for p in program.primitives if (p.derivation or {}).get("part") == "cell"}
check("every cell is drawn", len(cells) == len(BAR_RECORDS) * len(COLUMNS),
      f"{len(cells)} of {len(BAR_RECORDS) * len(COLUMNS)}")
check("marks keep their leading zero",
      [cells[(i, "mark")] for i in range(3)] == ["04", "05", "23"],
      str([cells.get((i, "mark")) for i in range(3)]))
check("counts are not turned into floats",
      [cells[(i, "total_bars")] for i in range(3)] == ["48", "87", "2187"])
check("every cell records its source row",
      all(p.derivation.get("source_row") is not None
          for p in program.primitives if (p.derivation or {}).get("part") == "cell"))

# --------------------------------------------------------------------------- #
section("3. Dataset field references are validated")
# --------------------------------------------------------------------------- #

bad = table_plan()
bad.operations[2].columns[0].field = "row_y"
report = validate_plan(bad, {"bars": BARS}, SETTINGS.standards())
missing = [i for i in report.issues if i.code == "DATASET_FIELD_MISSING"]
check("an invented field is rejected", not report.passed and bool(missing))
check("the error names the parameter",
      bool(missing) and missing[0].parameter == "columns[0].field",
      missing[0].parameter if missing else "no issue")
check("the error lists the fields that do exist",
      bool(missing) and set(missing[0].available_fields) == {"mark", "designation", "total_bars"})
check("the feedback line is actionable",
      bool(missing) and "has exactly these fields" in missing[0].as_feedback_line())

ok_report = validate_plan(table_plan(), {"bars": BARS}, SETTINGS.standards())
check("a correct table validates", ok_report.passed,
      str([i.code for i in ok_report.errors]))

# --------------------------------------------------------------------------- #
section("4. Table integrity is verified cell by cell")
# --------------------------------------------------------------------------- #

good_plan = table_plan()
good_program = expand_plan(good_plan, {"bars": BARS})
finding = verify_table_integrity(good_plan, good_program, {"bars": BARS})[0]
check("a faithful table passes", finding["passed"], str(finding["problems"]))
check("it counts cells, not just entities",
      finding["cells_drawn"] == finding["cells_expected"] == 9)

truncated = table_plan(max_rows=2)
f2 = verify_table_integrity(truncated, expand_plan(truncated, {"bars": BARS}), {"bars": BARS})[0]
check("dropping source records is caught", not f2["passed"],
      "truncation went unreported")

altered_plan = table_plan()
altered = expand_plan(altered_plan, {"bars": BARS})
for p in altered.primitives:
    d = p.derivation or {}
    if d.get("part") == "cell" and d.get("field") == "mark" and d.get("row_index") == 0:
        p.params["text"] = "4"
f3 = verify_table_integrity(altered_plan, altered, {"bars": BARS})[0]
check("a changed cell value is caught", not f3["passed"])
check("the mismatch names expected and drawn",
      any(m["expected"] == "04" and m["drawn"] == "4" for m in f3["mismatches"]))

narrow = table_plan(columns=[dict(c, width=20) for c in COLUMNS])
f4 = verify_table_integrity(narrow, expand_plan(narrow, {"bars": BARS}), {"bars": BARS})[0]
check("text wider than its column is caught", not f4["passed"])

rep = verify_requirements(good_plan, good_program, {"bars": BARS})
check("requirement coverage passes for a good table", rep.passed, str(rep.contradictions))
check("the requirement report carries the table findings", bool(rep.table_integrity))

placement = next(p for p in good_program.primitives if (p.derivation or {}).get("part") == "cell")
placement.params["position"][1] += 40
check("correct text in the wrong row is rejected",
      not verify_requirements(good_plan, good_program, {"bars": BARS}).passed)

requested = table_plan()
requested.requirements = [Requirement(
    id="R1", text="Show all marks and counts with the source subtitle",
    table={"dataset": "bars", "fields": [c["field"] for c in COLUMNS],
           "headings": [c["heading"] for c in COLUMNS], "subtitle": "FOR REVIEW",
           "row_height": 40},
)]
for label, changed in (
    ("omitting a requested column", {"columns": COLUMNS[:-1]}),
    ("changing the required subtitle", {"subtitle": "APPROVED"}),
    ("changing the required row height", {"row_height": 50}),
):
    changed_plan = table_plan(**changed)
    changed_plan.requirements = requested.requirements
    changed_report = verify_requirements(
        changed_plan, expand_plan(changed_plan, {"bars": BARS}), {"bars": BARS}
    )
    check(f"{label} fails table requirements", not changed_report.passed)

requested.requirements = [Requirement(id="R1", text="Review the general layout")]
unresolved = verify_requirements(requested, expand_plan(requested, {"bars": BARS}), {"bars": BARS})
check("unresolved mandatory requirements do not pass by default", not unresolved.passed)

# --------------------------------------------------------------------------- #
section("5. Existing capabilities still expand")
# --------------------------------------------------------------------------- #

COLS = NormalizedDataset(
    name="columns", source_file="f.xlsx", sheet="S", header_row=1,
    fields=[FieldMapping(field=f, source_header=f) for f in ("x", "y", "w", "d", "tag")],
    records=[{"source_row": 2 + i, "x": 1000.0 * i, "y": 0.0, "w": 450.0,
              "d": 450.0, "tag": f"C{i}"} for i in range(4)],
)
legacy = DrawingPlan(
    job_id=JOB, drawing_name="Legacy", datasets=["columns"],
    planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
    output=PlanOutput(dwg_name="l.dwg"),
    operations=[
        {"id": "L1", "type": "create_layer", "name": "A", "color": 1},
        {"id": "O1", "type": "draw_rectangles_from_data", "layer": "A", "dataset": "columns",
         "x_field": "x", "y_field": "y", "width_field": "w", "height_field": "d"},
        {"id": "O2", "type": "draw_circles_from_data", "layer": "A", "dataset": "columns",
         "x_field": "x", "y_field": "y", "radius": 50},
        {"id": "O3", "type": "add_texts_from_data", "layer": "A", "dataset": "columns",
         "x_field": "x", "y_field": "y", "text_field": "tag", "height": 100},
        {"id": "O4", "type": "draw_line", "layer": "A", "start": [0, 0], "end": [100, 0]},
        {"id": "O5", "type": "draw_circle", "layer": "A", "center": [0, 0], "radius": 25},
        {"id": "O6", "type": "draw_arc", "layer": "A", "center": [0, 0], "radius": 30,
         "start_angle": 0, "end_angle": 90},
        {"id": "O7", "type": "draw_rectangle", "layer": "A", "corner1": [0, 0],
         "corner2": [10, 10]},
        {"id": "O8", "type": "add_dimension", "layer": "A", "start": [0, 0],
         "end": [1000, 0], "dim_line": [500, -200]},
    ],
)
legacy_program = expand_plan(legacy, {"columns": COLS})
kinds = {}
for p in legacy_program.primitives:
    kinds[p.kind] = kinds.get(p.kind, 0) + 1
check("rectangles, circles and texts still expand from data",
      kinds.get("draw_rectangle") == 5 and kinds.get("draw_circle") == 5
      and kinds.get("add_text") == 4, str(kinds))
check("explicit primitives still expand",
      kinds.get("draw_line") == 1 and kinds.get("draw_arc") == 1
      and kinds.get("add_dimension") == 1, str(kinds))
check("data-driven geometry keeps its derivation",
      all(p.derivation for p in legacy_program.primitives if p.source_row is not None))

try:
    expand_plan(
        DrawingPlan(
            job_id=JOB, drawing_name="X", datasets=["nope"],
            planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
            output=PlanOutput(dwg_name="x.dwg"),
            operations=[{"id": "A", "type": "draw_table_from_data", "dataset": "nope",
                         "origin": [0, 0], "columns": COLUMNS, "row_height": 10,
                         "text_height": 5, "layer": "A"}],
        ),
        {},
    )
    check("a missing dataset is refused at expansion", False, "no error raised")
except PlanExpansionError:
    check("a missing dataset is refused at expansion", True)

# --------------------------------------------------------------------------- #
section("6. Approval covers the data, not just the plan")
# --------------------------------------------------------------------------- #

scratch = Path(tempfile.mkdtemp(prefix="autocad-ai-regression-"))
try:
    probe = Settings.load()
    probe.outputs_dir = scratch
    plans = PlanService(probe)
    store = DatasetStore(scratch)
    store.save(JOB, BARS)

    plan = table_plan()
    validation = validate_plan(plan, {"bars": BARS}, probe.standards())
    plans.record_approval(plan, True, source="cli_flag", validation=validation)
    check("a fresh approval is accepted", plans.check_approval(plan).approved)

    edited = BARS.model_copy(deep=True)
    edited.records[0]["total_bars"] = 999.0
    store.save(JOB, edited)
    try:
        plans.check_approval(plan)
        check("editing a dataset invalidates the approval", False, "still accepted")
    except ApprovalRejectedError as exc:
        check("editing a dataset invalidates the approval",
              "dataset" in exc.message.lower() or "program" in exc.message.lower(),
              exc.message)

    store.save(JOB, BARS)
    check("restoring the data makes it valid again", plans.check_approval(plan).approved)

    approval_file = json.loads((scratch / JOB / "approval.json").read_text("utf-8"))
    check("the record binds plan, datasets, program and standards",
          all(approval_file.get(k) for k in
              ("plan_hash", "dataset_hash", "program_hash", "standards_version", "standards_hash")),
          str({k: approval_file.get(k) for k in
               ("plan_hash", "dataset_hash", "program_hash", "standards_version", "standards_hash")}))
    del approval_file["program_hash"]
    (scratch / JOB / "approval.json").write_text(json.dumps(approval_file), encoding="utf-8")
    try:
        plans.check_approval(plan)
        check("an unbound approval needs renewal", False)
    except ApprovalRejectedError:
        check("an unbound approval needs renewal", True)
    with patch("application.services.execution_service.AutoCadAdapter",
               side_effect=AssertionError("AutoCAD was reached with incomplete requirements")):
        try:
            ExecutionService(probe).execute(requested, grant_approval="cli_flag")
            check("unresolved requirements block production execution", False)
        except DrawingValidationError as exc:
            check("unresolved requirements block production execution",
                  "requirements remain unresolved" in exc.message, exc.message)
finally:
    shutil.rmtree(scratch, ignore_errors=True)

section("7. Registered transformations retain provenance")
transform = TypeAdapter(list[Transformation])
steps = transform.validate_python([
    {"type": "group", "fields": ["designation"]},
    {"type": "filter", "field": "total_bars", "operator": "ge", "value": 48},
    {"type": "distinct", "fields": ["designation"]},
    {"type": "index", "output": "display_index", "start": 1},
    {"type": "grid", "x_output": "display_x", "y_output": "display_y", "columns": 2,
     "x_origin": 20, "x_step": 100, "y_step": 100},
    {"type": "calculate", "field": "total_bars", "operator": "multiply", "value": 2,
     "output": "double_total"},
    {"type": "select", "fields": ["mark", "display_index", "display_x", "double_total"]},
])
derived = transform_dataset(BARS, "display", steps)
check("grouping, distinct and selection retain row identities",
      [row["source_row"] for row in derived.records] == [4, 2]
      and derived.excluded_source_rows == [3])
check("grid and calculations are deterministic presentation fields",
      derived.records[1] == {"source_row": 2, "mark": "04", "display_index": 2,
                             "display_x": 120, "double_total": 96}
      and derived.presentation_fields == ["display_index", "display_x", "double_total"])
check("transformations leave source values intact",
      list(BARS.records[0]) == ["source_row", "mark", "designation", "total_bars"])


def verify_pc2_export(job: Path) -> None:
    """Compare saved DWG model space directly to source data and requested geometry."""
    source_file = Path(__file__).resolve().parent.parent / "sample-inputs/inputs/pc2_bar_schedule.json"
    source = json.loads(source_file.read_text(encoding="utf-8"))["bars"]
    native = json.loads((job / "native_entities.json").read_text(encoding="utf-8"))
    model = native["model_space"]
    fields = ("bar_mark", "bar_designation", "diameter_mm", "member_count",
              "bars_per_member", "total_bars", "cut_length_mm", "shape_code")
    headings = ("Bar Mark", "Designation", "Diameter", "Member Count",
                "Bars Per Member", "Total Bars", "Cut Length", "Shape Code")
    check("93 native model-space entities, in millimetres",
          native["insunits"] == 4 and Counter(e["type"] for e in model)
          == {"AcDbLine": 19, "AcDbText": 74})
    expected_rules = {((0, y, 0), (1200, y, 0)) for y in range(0, 361, 40)}
    expected_rules.update(((x, 0, 0), (x, 360, 0)) for x in range(0, 1201, 150))
    actual_rules = {
        (tuple(e["geometry"]["StartPoint"]), tuple(e["geometry"]["EndPoint"]))
        for e in model if e["type"] == "AcDbLine"
    }
    check("19 borders and separators match requested coordinates", actual_rules == expected_rules)
    cells = {}
    labels = {}
    correct_anchors = True
    fitted_texts = 0
    for entity in model:
        if entity["type"] != "AcDbText":
            continue
        g = entity["geometry"]
        x, y, z = g["TextAlignmentPoint"]
        correct_anchors &= z == 0 and g["Height"] == 12
        if y > 360:
            labels[g["TextString"]] = y
            continue
        column = int(x // 150)
        row = 8 - int(y // 40)
        anchor_offset = 75 if column in (0, 1, 7) else 145
        correct_anchors &= (y == 340 - row * 40 and x == column * 150 + anchor_offset
                            and (row, column) not in cells)
        lo, hi = g["BoundingBox"]
        fitted_texts += (column * 150 <= lo[0] <= hi[0] <= (column + 1) * 150
                         and y - 20 <= lo[1] <= hi[1] <= y + 20)
        cells[row, column] = g["TextString"]
    expected_cells = {(0, col): heading for col, heading in enumerate(headings)}
    expected_cells.update({
        (row, col): str(record[field])
        for row, record in enumerate(source, 1) for col, field in enumerate(fields)
    })
    check("all 64 source values and eight headings match", len(source) == 8 and cells == expected_cells)
    check("text anchors, heights and fit match", correct_anchors and fitted_texts == 72)
    check("the two labels match in reading order", sorted(labels, key=labels.get, reverse=True)
          == ["PC2 BAR BENDING SCHEDULE", "SOURCE SCHEDULE - FOR REVIEW"])


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--pc2-job", type=Path, help="Also verify an exported PC2 job.")
args = parser.parse_args()
if args.pc2_job:
    section("8. Saved PC2 drawing matches its source")
    verify_pc2_export(args.pc2_job)

# --------------------------------------------------------------------------- #
print()
print("=" * 60)
print(f"{len(PASSED)} passed, {len(FAILED)} failed")
for label, detail in FAILED:
    print(f"  FAILED  {label}: {detail}")
sys.exit(1 if FAILED else 0)
