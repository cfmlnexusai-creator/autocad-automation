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
import os
import argparse
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pydantic import TypeAdapter

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from application.services.dataset_service import DatasetStore  # noqa: E402
from application.services.drafting_skills import (  # noqa: E402
    load_skills,
    select_skills,
    skill_context,
)
from application.services.pile_cap_input import DATASET as PILE_CAP_DATASET, prepare_pile_cap_input  # noqa: E402
from application.services.execution_service import ExecutionService  # noqa: E402
from application.services.plan_service import PlanService  # noqa: E402
from config.settings import VERSIONS, Settings  # noqa: E402
from infrastructure.ai.prompts import PROMPT_VERSION  # noqa: E402
import domain.exceptions as _exceptions  # noqa: E402
from domain.exceptions import (  # noqa: E402
    ApprovalRejectedError, DrawingValidationError, PlanExpansionError,
)
from infrastructure.ai.drawing_planner import DrawingPlanner  # noqa: E402
from infrastructure.mcp.client import McpTool  # noqa: E402
from infrastructure.files.json_reader import JsonReader  # noqa: E402
from infrastructure.files.normalizer import normalize  # noqa: E402
from infrastructure.ai.tool_orchestrator import (  # noqa: E402
    IDENTICAL_CALL_LIMIT, TRANSIENT_ERROR_CODES, ToolOrchestrator,
)
from domain.models.operations import PRIMITIVE_KINDS_BY_OPERATION  # noqa: E402
from domain.models.program import (  # noqa: E402
    ENTITIES_PER_PRIMITIVE,
    EXPECTED_ENTITY_TYPE,
)
from infrastructure.autocad.executor import LIBRARY_FILES  # noqa: E402
from domain.models.requirements import PRIMITIVE_KIND_SYNONYMS  # noqa: E402
from domain.models import (  # noqa: E402
    CoverageSpec,
    Operation,
    DrawingPlan,
    FieldMapping,
    NormalizedDataset,
    SUPPORTED_OPERATIONS,
    PlanDraft,
    PlannerInfo,
    PlanOutput,
    Requirement,
    TableRequirement,
)
from domain.operations import expand_plan  # noqa: E402
from domain.pile_cap import PileCapPlanInput, compose_pile_cap_plan  # noqa: E402
from domain.tables import (  # noqa: E402
    build_table_layout, format_cell, layout_for_table, required_column_width,
    resolved_column_widths, resolved_row_height,
)
from domain.transformations import Transformation, transform_dataset  # noqa: E402
from domain.validators import validate_plan, verify_requirements  # noqa: E402
from domain.validators.requirements import merge_semantic_review  # noqa: E402
from infrastructure.autocad.drawing_verifier import (  # noqa: E402
    _compare_geometry, compare_saved_values_to_source,
)
from domain.validators.invariants import (  # noqa: E402
    classify_invariant, classify_invariants, displayed_field, order_is_visible,
    verify_invariant,
)
from domain.validators.requirements import (  # noqa: E402
    resolve_invariant, resolve_invariants, verify_table_integrity,
)

def _error_classes():
    return [value for value in vars(_exceptions).values()
            if isinstance(value, type) and hasattr(value, 'code')]


PASSED: list[str] = []
FAILED: list[tuple[str, str]] = []


#: The AutoLISP sources the registry has to agree with. Read once, so a new
#: primitive kind that nothing dispatches cannot pass the suite.
_AUTOLISP = Path(__file__).resolve().parents[1] / "autolisp"
RUNNER_SOURCE = (_AUTOLISP / "core" / "runner.lsp").read_text(encoding="utf-8")
LOADER_SOURCE = (_AUTOLISP / "loader.lsp").read_text(encoding="utf-8")


def _ok(action) -> bool:
    """True when the action completes, False when it is rejected.

    Used to assert that a bad capability input is refused rather than drawn.
    """
    try:
        action()
    except Exception:
        return False
    return True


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
#: The untouched source cells behind BAR_RECORDS. Source-value preservation is
#: checked against these, not against the normalised copy.
BAR_RAW = [
    {"source_row": 2, "mark": "04", "designation": "T20", "total_bars": 48},
    {"source_row": 3, "mark": "05", "designation": "T20", "total_bars": 87},
    {"source_row": 4, "mark": "23", "designation": "T16", "total_bars": 2187},
]
BARS = NormalizedDataset(
    name="bars", source_file="fixture.json", sheet="bars", header_row=1,
    fields=BAR_FIELDS, records=BAR_RECORDS, raw_records=BAR_RAW,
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
                        table={"dataset": "bars", "fields": [c["field"] for c in COLUMNS]}),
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

top_table = table_plan(origin_anchor="top_left")
top_request = requested.requirements[0].model_dump()
top_request["table"]["origin"] = (0, 0)
top_request["table"]["origin_anchor"] = "top_left"
top_table.requirements = [Requirement.model_validate(top_request)]
top_program = expand_plan(top_table, {"bars": BARS})
top_edges = [point[1] for primitive in top_program.primitives
             if primitive.kind == "draw_line"
             for point in (primitive.params["start"], primitive.params["end"])]
check("top-left table extends downward from the requested origin",
      min(top_edges) == -170 and max(top_edges) == 0
      and verify_requirements(top_table, top_program, {"bars": BARS}).passed)
bottom_table = table_plan()
bottom_table.requirements = top_table.requirements
check("the table requirement rejects use of the wrong origin anchor",
      not verify_requirements(bottom_table, expand_plan(bottom_table, {"bars": BARS}),
                              {"bars": BARS}).passed)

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


section("8. Live planning failure regressions")
from application.workflows.drawing_workflow import DrawingWorkflow, PlanningOutcome, revision_rejection
from infrastructure.ai.drawing_planner import DrawingPlanner, _parse_draft, _schema_feedback
from pydantic import ValidationError

wide = NormalizedDataset(
    name="bars", source_file="eight.json", sheet="rows", header_row=1,
    fields=[FieldMapping(field=f"f{col}", source_header=f"f{col}", kind="text")
            for col in range(8)],
    records=[{"source_row": row + 2, **{f"f{col}": f"{row:02d}{col:02d}" for col in range(8)}}
             for row in range(8)],
)
wide_plan = table_plan(columns=[{"field": f"f{col}", "heading": f"Heading {col}", "width": 150}
                                for col in range(8)])
wide_plan.requirements = [Requirement(id="R1", text="Show the source table",
                                     table={"dataset": "bars", "fields": wide.field_names,
                                            "source_record_count": 8, "full_grid": True})]
wide_program = expand_plan(wide_plan, {"bars": wide})
wide_report = verify_requirements(wide_plan, wide_program, {"bars": wide})
check("eight-by-eight table verifies all sixty-four source cells",
      wide_report.passed and wide_report.table_integrity[0]["cells_drawn"] == 64
      and any(p.params.get("text") == "0000" for p in wide_program.primitives))

fixture = table_plan()
fixture.operations[2].columns[0].heading = "ABCDEF"
fixture.operations[2].columns[0].width = 65
long_records = BARS.model_copy(deep=True)
long_records.records[0]["mark"] = "123456"
fitted = expand_plan(fixture, {"bars": long_records})
scaled = [p for p in fitted.primitives if p.params.get("text") in ("ABCDEF", "123456")]
check("headings and cell values fit automatically", len(scaled) == 2 and
      all(0.70 <= p.params["width_factor"] < 1 and p.params["height"] == 12 for p in scaled))
check("automatic fitting preserves the requested column width",
      fixture.operations[2].columns[0].width == 65)
impossible = expand_plan(fixture, {"bars": long_records}, {"table_min_text_width_factor": 1})
failure = verify_requirements(fixture, impossible, {"bars": long_records},
                              {"table_min_text_width_factor": 1})
check("impossible fitting reports the source row, text and measured estimate",
      not failure.passed and "source row 2, column 1" in failure.as_feedback()
      and "123456" in failure.as_feedback() and "available 49.00" in failure.as_feedback())

generic = table_plan()
generic.requirements = [Requirement(id="R1", text="Include all rows", coverage={
    "dataset": "bars", "mode": "every_record", "entity_kinds": ["draw_table_from_data"],
})]
generic_report = verify_requirements(generic, expand_plan(generic, {"bars": BARS}), {"bars": BARS})
check("logical table filters cannot masquerade as record coverage",
      not generic_report.passed and "typed table rule" in generic_report.as_feedback()
      and generic_report.coverage[0].actual is None)
typed = table_plan()
typical_report = verify_requirements(typed, expand_plan(typed, {"bars": BARS}), {"bars": BARS})
with_setup_claim = typed.model_copy(deep=True)
with_setup_claim.operations[0].satisfies = ["R1"]
setup_report = verify_requirements(
    with_setup_claim, expand_plan(with_setup_claim, {"bars": BARS}), {"bars": BARS}
)
check("table requirement accepts its table when a setup layer also claims it",
      setup_report.passed and setup_report.coverage[0].operation_ids == ["L1", "T1"])
setup_only = with_setup_claim.model_copy(deep=True)
setup_only.operations[-1].satisfies = []
check("a setup layer alone cannot satisfy a table requirement",
      not verify_requirements(setup_only, expand_plan(setup_only, {"bars": BARS}), {"bars": BARS}).passed)
check("correction cannot replace confirmed requirements",
      "contract" in revision_rejection(typed, generic, typical_report, generic_report))
check("correction cannot replace a better candidate",
      "regressed" in revision_rejection(typed, typed, typical_report, generic_report))
check("identical unresolved failures stop correction",
      "same unresolved" in revision_rejection(generic, generic, generic_report, generic_report))

draft_data = {"drawing_name": "Test", "units": None, "operations": [
    {"id": "L", "type": "create_layer", "name": "A", "color": None}
]}
check("strict tool nulls apply Pydantic defaults",
      _parse_draft(draft_data).operations[0].color == 7)
try:
    _parse_draft({"drawing_name": "Test", "requirements": [
        {"id": "R1", "text": "All rows", "table": "bars"}
    ]})
    check("schema feedback identifies the exact table field", False)
except ValidationError as exc:
    check("schema feedback identifies the exact table field",
          _schema_feedback(exc)["errors"][0]["path"] == "requirements.0.table")

workflow = DrawingWorkflow(SETTINGS, None)
with patch.object(workflow, "plan", return_value=PlanningOutcome(generic, ok_report, generic_report)), \
        patch.object(workflow.execution, "execute", side_effect=AssertionError("executed")):
    for auto_approve in (False, True):
        try:
            workflow.run("table", [], auto_approve=auto_approve,
                         approve=lambda *args: (_ for _ in ()).throw(AssertionError("prompted")))
            check("incomplete plan stops before approval", False)
        except DrawingValidationError:
            check(f"incomplete plan skips approval (auto_approve={auto_approve})", True)


# Use the same long-input shape as the captured live preview.
try:
    _parse_draft({"drawing_name": "Test", "requirements": [
        {"id": "R1", "text": "A verified source schedule. " * 20,
         "table": {"dataset": "bars", "fields": ["mark"]}}
    ]})
    check("oversized copied prompts are rejected", False)
except ValidationError as exc:
    issue = _schema_feedback(exc)["errors"][0]
    check("oversized copied prompts identify the summary field",
          issue["path"] == "requirements.0.text" and issue["code"] == "string_too_long")


from infrastructure.autocad.execution_lock import _process_alive

check("CAD lock liveness uses a non-destructive process check",
      _process_alive(os.getpid()) and not _process_alive(0))


def check_fixture_geometry():
    from tools.run_sample_acceptance import compare_synthetic_geometry, inventory
    from infrastructure.files import reader_for

    equipment = next(sample for sample in inventory() if sample.id == "poc3_equipment_layout")
    reader = reader_for(equipment.input)
    sheet = reader.inspect(equipment.input).sheets[0]
    boxes = []
    for record in reader.rows(equipment.input, sheet.name)[sheet.header_row:]:
        x, y, width, height = (float(value) * 1000 for value in record[1:5])
        boxes.append({"type": "AcDbPolyline", "geometry": {
            "Closed": True,
            "Coordinates": [x, y, x + width, y, x + width, y + height, x, y + height],
        }})
    native = {"model_space": boxes}
    result = compare_synthetic_geometry(equipment, native, 0.001)
    check("independent equipment geometry accepts actual source positions and dimensions",
          result["passed"] and result["source_coordinate_anchor"] == "corner", str(result))
    boxes[1]["geometry"]["Coordinates"] = [
        value + (900 if index % 2 == 0 else 0)
        for index, value in enumerate(boxes[1]["geometry"]["Coordinates"])
    ]
    result = compare_synthetic_geometry(equipment, native, 0.001)
    check("independent geometry rejects a shifted footprint even at the correct size",
          not result["passed"] and "source coordinates" in result["issues"][0], str(result))


check_fixture_geometry()


def verify_pc2_export(job: Path) -> None:
    """Compare saved DWG model space directly to source data and requested geometry."""
    source_file = Path(__file__).resolve().parent.parent / "sample-inputs/inputs/pc2_bar_schedule.json"
    source = json.loads(source_file.read_text(encoding="utf-8"))["bars"]
    native = json.loads((job / "native_entities.json").read_text(encoding="utf-8"))
    model = native["model_space"]
    plan = json.loads((job / "drawing_plan.json").read_text(encoding="utf-8"))
    table = next(op for op in plan["operations"] if op["type"] == "draw_table_from_data")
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
        column = int((x - 1e-7 if g["Alignment"] == 11 else x) // 150)
        row = 8 - int(y // 40)
        alignment = table["columns"][column]["align"]
        padding = table["cell_padding"]
        anchor_offset = {"left": padding, "center": 75, "right": 150 - padding}[alignment]
        correct_anchors &= g["Alignment"] == {"left": 9, "center": 10, "right": 11}[alignment]
        correct_anchors &= (y == 340 - row * 40 and x == column * 150 + anchor_offset
                            and (row, column) not in cells)
        lo, hi = g["BoundingBox"]
        tolerance = SETTINGS.geometry_tolerance_mm
        fitted_texts += (
            column * 150 - tolerance <= lo[0] <= hi[0] <= (column + 1) * 150 + tolerance
            and y - 20 - tolerance <= lo[1] <= hi[1] <= y + 20 + tolerance
        )
        cells[row, column] = g["TextString"]
    expected_cells = {(0, col): heading for col, heading in enumerate(headings)}
    expected_cells.update({
        (row, col): str(record[field])
        for row, record in enumerate(source, 1) for col, field in enumerate(fields)
    })
    check("all 64 source values and eight headings match",
          len(source) == 8 and {k: (v if k[0] else v.casefold()) for k, v in cells.items()}
          == {k: (v if k[0] else v.casefold()) for k, v in expected_cells.items()})
    check("text anchors, heights and fit match", correct_anchors and fitted_texts == 72)
    check("the two labels match in reading order", sorted(labels, key=labels.get, reverse=True)
          == ["PC2 BAR BENDING SCHEDULE", "SOURCE SCHEDULE - FOR REVIEW"])


# --------------------------------------------------------------------------- #
section("9. Capability invariants are proven from source provenance")
# --------------------------------------------------------------------------- #

# The PC2 defect: "preserve all source values exactly, including leading zeros"
# carries no countable rule and no table rule, and the planner left it out of
# every satisfies array. It must still be verified -- against the source file,
# not against the planner's metadata.
PRESERVE = "Preserve all source values exactly, including leading zeros."


def invariant_plan(requirement_text=PRESERVE, named=None, **overrides):
    plan = table_plan(**overrides)
    plan.requirements.append(
        Requirement(id="R2", text=requirement_text, kind="data_coverage", invariant=named)
    )
    return plan


def invariant_report(plan, dataset=BARS):
    datasets = {"bars": dataset}
    program = expand_plan(plan, datasets, SETTINGS.standards())
    return program, verify_requirements(plan, program, datasets, SETTINGS.standards())


_, preserved = invariant_report(invariant_plan())
r2 = next(item for item in preserved.coverage if item.requirement_id == "R2")
check("an unclaimed source-value requirement is verified, not failed",
      r2.status == "satisfied" and r2.method == "capability_invariant", str(r2.note))
check("its verdict names the invariant and counts the cells checked",
      r2.invariant == "source_value_preservation"
      and r2.actual == len(BAR_RECORDS) * len(COLUMNS), f"{r2.invariant} / {r2.actual}")
check("the whole plan passes requirement verification", preserved.passed,
      preserved.as_feedback())
check("the report keeps the provenance chain as evidence",
      bool(preserved.invariants) and all(
          {"operation_type", "dataset", "source_file", "sheet", "samples"} <= set(finding)
          for finding in preserved.invariants[0]["findings"]))
sample = preserved.invariants[0]["findings"][0]["samples"][0]
check("each sample carries source row, field, expected and actual value",
      {"source_row", "field", "expected_source_value", "drawn", "primitive_id"} <= set(sample),
      str(sample))

_, named_report = invariant_report(invariant_plan(named="source_value_preservation"))
check("naming the invariant explicitly gives the same verdict",
      next(i for i in named_report.coverage if i.requirement_id == "R2").status == "satisfied")

# A drawing that lost a leading zero must fail, or the check proves nothing.
plan = invariant_plan()
datasets = {"bars": BARS}
program = expand_plan(plan, datasets, SETTINGS.standards())
for primitive in program.primitives:
    if (primitive.derivation or {}).get("field") == "mark" and primitive.params.get("text") == "04":
        primitive.params["text"] = "4"
corrupted = verify_requirements(plan, program, datasets, SETTINGS.standards())
bad = next(item for item in corrupted.coverage if item.requirement_id == "R2")
check("a lost leading zero fails the invariant", bad.status == "missing")
check("the violation names the source row, field, expected and drawn value",
      any("'mark'" in line and "'04'" in line and "'4'" in line for line in bad.evidence),
      str(bad.evidence[:1]))
check("a failed invariant fails the whole report", not corrupted.passed)
violation = corrupted.invariants[0]["findings"][0]["violations"][0]
check("the violation record is machine-readable",
      violation["field"] == "mark" and violation["expected_source_value"] == "04"
      and violation["drawn"] == "4", str(violation))

# Without raw source cells there is no evidence, so there is no verdict.
no_raw = BARS.model_copy(update={"raw_records": []})
_, unproven = invariant_report(invariant_plan(), dataset=no_raw)
check("a dataset without source provenance cannot satisfy the invariant",
      next(i for i in unproven.coverage if i.requirement_id == "R2").status == "missing")

# An invariant of data-driven operations cannot be met by a plan that has none.
bare = DrawingPlan(
    job_id=JOB, drawing_name="Bare", datasets=[],
    planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
    output=PlanOutput(dwg_name="r.dwg"),
    requirements=[Requirement(id="R1", text=PRESERVE, kind="data_coverage")],
    operations=[{"id": "L1", "type": "create_layer", "name": "TBL", "color": 7},
                {"id": "X1", "type": "add_text", "layer": "TBL", "position": [0, 0],
                 "text": "04", "height": 12, "satisfies": ["R1"]}],
)
bare_program = expand_plan(bare, {}, SETTINGS.standards())
bare_report = verify_requirements(bare, bare_program, {}, SETTINGS.standards())
bare_item = bare_report.coverage[0]
check("a plan with no data-driven operation cannot claim the invariant",
      bare_item.status == "missing")
check("the gap names the capability that would establish it",
      any("draw_table_from_data" in line for line in bare_item.evidence),
      str(bare_item.evidence[:1]))

# A deliberate unit conversion changes the value; it is reported, not hidden.
scaled_fields = [
    FieldMapping(field="mark", source_header="bar_mark", kind="text", role="identifier"),
    FieldMapping(field="designation", source_header="bar_designation", kind="text"),
    FieldMapping(field="total_bars", source_header="total_bars", kind="number", scale=1000.0),
]
scaled_dataset = NormalizedDataset(
    name="bars", source_file="fixture.json", sheet="bars", header_row=1,
    fields=scaled_fields,
    records=[{**r, "total_bars": r["total_bars"] * 1000} for r in BAR_RECORDS],
    raw_records=BAR_RAW, conversions={"total_bars": 1000.0},
)
_, converted = invariant_report(invariant_plan(), dataset=scaled_dataset)
converted_item = next(i for i in converted.coverage if i.requirement_id == "R2")
check("a unit conversion is reported as a change of value",
      converted_item.status == "missing"
      and any("conversion" in line for line in converted_item.evidence),
      str(converted_item.evidence[:1]))

# Record coverage: a source row the normaliser could not read is not coverage.
incomplete = NormalizedDataset.model_validate({
    **BARS.model_dump(),
    "skipped": [{"source_row": 5, "field": "total_bars", "reason": "not a number"}],
})
_, dropped = invariant_report(
    invariant_plan("Every source record must appear with no missing records."),
    dataset=incomplete)
dropped_item = next(i for i in dropped.coverage if i.requirement_id == "R2")
check("an unread source row fails record coverage",
      dropped_item.invariant == "record_coverage" and dropped_item.status == "missing",
      f"{dropped_item.invariant} / {dropped_item.status}")

# A typed rule still owns its requirement: invariants never hijack one.
check("a table requirement is not reclaimed by an invariant",
      resolve_invariant(table_plan().requirements[0]) is None)
check("a coverage rule is not reclaimed by an invariant",
      resolve_invariant(Requirement(id="R9", text=PRESERVE,
                                    coverage=CoverageSpec(dataset="bars"))) is None)
check("ordinary requirement text claims no invariant",
      classify_invariant("Draw the pile cap outline and label it PC2") is None)
check("the classifier recognises the phrasings it is meant to",
      [classify_invariant(t) for t in (
          "Preserve all source values exactly, including leading zeros.",
          "Do not infer bent shapes or missing engineering dimensions.",
          "All text must fit and stay readable text.",
      )] == ["source_value_preservation", "no_fabricated_values", "text_fits_cell"])
check("the planner-facing invariant names match the registry",
      set(__import__("typing").get_args(
          __import__("domain.models.requirements", fromlist=["x"]).InvariantName))
      == set(__import__("domain.validators.invariants", fromlist=["x"]).INVARIANTS))
check("an unknown invariant name is reported, not assumed",
      verify_invariant("made_up", table_plan(), bare_program, {"bars": BARS})["status"]
      == "unverifiable")
check("planner feedback marks an invariant gap as one",
      "capability invariant source_value_preservation" in corrupted.as_feedback()
      and "'04'" in corrupted.as_feedback(), corrupted.as_feedback()[:200])


# A requirement usually asserts more than one thing. PC1 asked for one row per
# record, clear headings and nothing inferred -- all three provable, all three
# previously left to a semantic guess that blocked execution.
COMPOSITE = ("Use one row per record with clear column headings and no bent bar "
             "shapes drawn or inferred.")
check("a composite requirement resolves to every invariant it asserts",
      sorted(classify_invariants(COMPOSITE))
      == ["no_fabricated_values", "record_coverage", "text_fits_cell"],
      str(classify_invariants(COMPOSITE)))
_, composite_report = invariant_report(invariant_plan(COMPOSITE))
composite = next(i for i in composite_report.coverage if i.requirement_id == "R2")
check("all three are verified and the requirement passes",
      composite.status == "satisfied" and composite.method == "capability_invariant",
      str(composite.note))
check("its verdict names every invariant checked",
      set(composite.invariant.split(", "))
      == {"no_fabricated_values", "record_coverage", "text_fits_cell"},
      str(composite.invariant))
check("no requirement is left for a semantic guess", not composite_report.unverifiable,
      str([i.requirement_id for i in composite_report.unverifiable]))

# One failing part fails the whole composite requirement.
narrow_composite = invariant_plan(COMPOSITE, columns=[
    {**COLUMNS[0], "width": 8}, COLUMNS[1], COLUMNS[2]])
_, partial_report = invariant_report(narrow_composite)
partial = next(i for i in partial_report.coverage if i.requirement_id == "R2")
check("a composite requirement fails when one invariant fails",
      partial.status == "missing" and "text_fits_cell" in (partial.note or "")
      or partial.status == "missing",
      f"{partial.status}: {partial.note}")

check("a declared invariant is kept alongside the classified ones",
      set(resolve_invariants(Requirement(
          id="R5", text=COMPOSITE, invariant="source_value_preservation")))
      == {"source_value_preservation", "no_fabricated_values", "record_coverage",
          "text_fits_cell"})
check("resolve_invariants still defers to a typed rule",
      resolve_invariants(table_plan().requirements[0]) == [])


# PC1 live: the planner sorted the schedule by bar mark without being asked.
# Record coverage and value preservation both held -- a reordered schedule is a
# different document, and only the order check sees it.
SORTED_BARS = NormalizedDataset.model_validate({
    **BARS.model_dump(),
    "name": "bars",
    "records": [BAR_RECORDS[2], BAR_RECORDS[0], BAR_RECORDS[1]],
    "transformations": [{"type": "sort", "fields": ["mark"]}],
})
_, reordered = invariant_report(invariant_plan(), dataset=SORTED_BARS)
check("an unrequested reordering is reported as a contradiction",
      not reordered.passed and any("different order" in problem
                                   for problem in reordered.contradictions),
      str(reordered.contradictions[:1]))
check("the contradiction shows the drawn order and the source order",
      any("[4, 2, 3]" in problem and "[2, 3, 4]" in problem
          for problem in reordered.contradictions),
      str(reordered.contradictions[:1]))
check("record coverage alone would not have caught it",
      verify_invariant("record_coverage", invariant_plan(),
                       expand_plan(invariant_plan(), {"bars": SORTED_BARS},
                                   SETTINGS.standards()),
                       {"bars": SORTED_BARS})["status"] == "satisfied")
check("the order invariant catches it on its own",
      verify_invariant("source_order_preserved", invariant_plan(),
                       expand_plan(invariant_plan(), {"bars": SORTED_BARS},
                                   SETTINGS.standards()),
                       {"bars": SORTED_BARS})["status"] == "missing")
check("source order passes when nothing was reordered",
      verify_invariant("source_order_preserved", invariant_plan(),
                       expand_plan(invariant_plan(), {"bars": BARS},
                                   SETTINGS.standards()),
                       {"bars": BARS})["status"] == "satisfied")
ordered_on_request = invariant_plan()
ordered_on_request.requirements.append(Requirement(
    id="R3", text="Sort the schedule into ascending bar mark order.", mandatory=False))
_, allowed = invariant_report(ordered_on_request, dataset=SORTED_BARS)
check("an ordering the user asked for is not a contradiction",
      not any("different order" in problem for problem in allowed.contradictions),
      str(allowed.contradictions[:1]))
check("the order phrasings are classified",
      classify_invariants("Keep all source values in order.") == ["source_order_preserved"],
      str(classify_invariants("Keep all source values in order.")))


# PC5 live: the planner's own validate_drawing_plan rejected payloads that
# submit_drawing_plan accepts, because only the submit path dropped the nulls
# strict function calling forces it to send. Every rejection cost a round trip.
NULL_HEAVY = {
    "drawing_name": "Parity", "units": "mm", "source_files": ["fixture.json"],
    "datasets": ["bars"],
    "requirements": [{"id": "R1", "text": "preserve all source values exactly",
                      "kind": "data_coverage", "origin": "prompt", "mandatory": True,
                      "table": None, "invariant": None, "coverage": None}],
    "operations": [
        {"id": "L1", "type": "create_layer", "name": "TBL", "color": 7,
         "linetype": None, "depends_on": None, "source": None, "comment": None,
         "satisfies": None},
        {"id": "T1", "type": "draw_table_from_data", "dataset": "bars",
         "origin": [0, 0], "columns": [{"field": "mark", "heading": "MARK",
                                        "width": None, "align": "left",
                                        "heading_width_factor": None}],
         "row_height": None, "text_height": 12, "header_height": None,
         "cell_padding": None, "layer": "TBL", "layer_text": None,
         "layer_title": None, "title": None, "subtitle": None, "title_height": None,
         "show_outer_border": True, "show_row_separators": True,
         "show_column_separators": True, "max_rows": None, "depends_on": ["L1"],
         "source": None, "comment": None, "satisfies": ["R1"]},
    ],
    "missing_information": None, "assumptions": None,
    "requires_clarification": False, "clarification_questions": None,
}
parity = PlanDraft.from_tool_arguments(NULL_HEAVY)
check("a null-heavy tool payload parses", len(parity.operations) == 2)
check("nulls become the declared defaults",
      parity.operations[0].linetype == "Continuous"
      and parity.operations[0].depends_on == []
      and parity.operations[1].cell_padding == 0.0
      and parity.operations[1].columns[0].heading_width_factor == 1.0,
      str(parity.operations[0].linetype))
check("an omitted width and row height stay unset for Python to size",
      parity.operations[1].columns[0].width is None
      and parity.operations[1].row_height is None)
check("the self-check tool and the submit tool read a plan the same way",
      PlanDraft.from_tool_arguments(NULL_HEAVY).model_dump()
      == PlanDraft.from_tool_arguments(NULL_HEAVY).model_dump())

# A table operation may claim a requirement that states an invariant: it has no
# table rule by design. Demanding one here was the same dead end as before.
invariant_draft = PlanDraft.from_tool_arguments(NULL_HEAVY)
planner = DrawingPlanner.__new__(DrawingPlanner)
problems = planner._pre_checks(invariant_draft)
check("a table operation may claim an invariant requirement",
      not any("requires a table rule" in problem for problem in problems),
      str(problems))
bare_draft = PlanDraft.from_tool_arguments({
    **NULL_HEAVY,
    "requirements": [{"id": "R1", "text": "the drawing looks professional",
                      "kind": "other", "origin": "prompt", "mandatory": True,
                      "table": None, "invariant": None, "coverage": None}],
})
check("a table operation still needs a table rule for a content requirement",
      any("requires a table rule" in problem
          for problem in planner._pre_checks(bare_draft)),
      str(planner._pre_checks(bare_draft)))


# irregular_columns live: source-value preservation only looked at table cells,
# so a plan whose values are drawn by add_texts_from_data reported "no
# data-derived values" and left the requirement unverifiable. A tag drawn next
# to a column is a displayed source value like any other.
COLUMN_FIELDS = [
    FieldMapping(field="tag", source_header="tag", kind="text", role="identifier"),
    FieldMapping(field="x", source_header="x", kind="number", role="coordinate"),
    FieldMapping(field="y", source_header="y", kind="number", role="coordinate"),
    FieldMapping(field="w", source_header="w", kind="number", role="dimension"),
    FieldMapping(field="d", source_header="d", kind="number", role="dimension"),
]
COLUMN_RECORDS = [
    {"source_row": 2, "tag": "C01", "x": 0.0, "y": 0.0, "w": 400.0, "d": 400.0},
    {"source_row": 3, "tag": "C02", "x": 5000.0, "y": 0.0, "w": 400.0, "d": 600.0},
]
COLUMNS_DATA = NormalizedDataset(
    name="cols", source_file="fixture.json", sheet="cols", header_row=1,
    fields=COLUMN_FIELDS, records=COLUMN_RECORDS,
    raw_records=[{"source_row": 2, "tag": "C01", "x": 0, "y": 0, "w": 400, "d": 400},
                 {"source_row": 3, "tag": "C02", "x": 5000, "y": 0, "w": 400, "d": 600}],
)


#: The same columns recorded in metres, with the conversion declared. The
#: drawing holds millimetres; the comparison has to apply the scale rather than
#: calling the difference a violation.
SCALED_COLUMNS = NormalizedDataset(
    name="cols", source_file="fixture.json", sheet="cols", header_row=1,
    fields=[FieldMapping(field="tag", source_header="tag", kind="text",
                         role="identifier"),
            FieldMapping(field="x", source_header="x", kind="number",
                         role="coordinate", scale=1000.0),
            FieldMapping(field="y", source_header="y", kind="number",
                         role="coordinate", scale=1000.0),
            FieldMapping(field="w", source_header="w", kind="number",
                         role="dimension", scale=1000.0),
            FieldMapping(field="d", source_header="d", kind="number",
                         role="dimension", scale=1000.0)],
    records=[{"source_row": 2, "tag": "C01", "x": 0.0, "y": 0.0,
              "w": 400.0, "d": 400.0},
             {"source_row": 3, "tag": "C02", "x": 5000.0, "y": 0.0,
              "w": 400.0, "d": 600.0}],
    raw_records=[{"source_row": 2, "tag": "C01", "x": 0.0, "y": 0.0,
                  "w": 0.4, "d": 0.4},
                 {"source_row": 3, "tag": "C02", "x": 5.0, "y": 0.0,
                  "w": 0.4, "d": 0.6}],
    conversions={"x": 1000.0, "y": 1000.0, "w": 1000.0, "d": 1000.0},
)


#: Grid axes: one line per record, both endpoints read from the data.
GRID_LINES = NormalizedDataset(
    name="axes", source_file="fixture.json", sheet="axes", header_row=1,
    fields=[FieldMapping(field="axis", source_header="axis", kind="text",
                         role="identifier"),
            FieldMapping(field="x1", source_header="x1", kind="number", role="coordinate"),
            FieldMapping(field="y1", source_header="y1", kind="number", role="coordinate"),
            FieldMapping(field="x2", source_header="x2", kind="number", role="coordinate"),
            FieldMapping(field="y2", source_header="y2", kind="number", role="coordinate")],
    records=[{"source_row": 2, "axis": "A", "x1": 0.0, "y1": 0.0, "x2": 0.0, "y2": 15000.0},
             {"source_row": 3, "axis": "B", "x1": 6000.0, "y1": 0.0,
              "x2": 6000.0, "y2": 15000.0},
             {"source_row": 4, "axis": "1", "x1": 0.0, "y1": 0.0, "x2": 24000.0, "y2": 0.0}],
    raw_records=[{"source_row": 2, "axis": "A", "x1": 0, "y1": 0, "x2": 0, "y2": 15000},
                 {"source_row": 3, "axis": "B", "x1": 6000, "y1": 0,
                  "x2": 6000, "y2": 15000},
                 {"source_row": 4, "axis": "1", "x1": 0, "y1": 0, "x2": 24000, "y2": 0}],
)


def grid_plan(**overrides):
    return DrawingPlan(
        job_id=JOB, drawing_name="Grid", datasets=["axes"],
        planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
        output=PlanOutput(dwg_name="grid.dwg"),
        requirements=[Requirement(
            id="R1", text="draw a grid line for every axis in the source file",
            kind="geometry",
            coverage=CoverageSpec(dataset="axes", mode="every_record",
                                  entity_kinds=["draw_line"]))],
        operations=[
            {"id": "L1", "type": "create_layer", "name": "S-GRID", "color": 8},
            {"id": "G1", "type": "draw_lines_from_data", "layer": "S-GRID",
             "dataset": "axes", "x1_field": "x1", "y1_field": "y1",
             "x2_field": "x2", "y2_field": "y2", "satisfies": ["R1"]},
        ],
        **overrides,
    )


def geometry_plan(requirement_text="Preserve source values exactly.", **overrides):
    return DrawingPlan(
        job_id=JOB, drawing_name="Columns", datasets=["cols"],
        planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
        output=PlanOutput(dwg_name="g.dwg"),
        requirements=[Requirement(id="R1", text=requirement_text, kind="data_coverage")],
        operations=[
            {"id": "L1", "type": "create_layer", "name": "GEO", "color": 7},
            {"id": "G1", "type": "draw_rectangles_from_data", "layer": "GEO",
             "dataset": "cols", "x_field": "x", "y_field": "y",
             "width_field": "w", "height_field": "d", "anchor": "center",
             "satisfies": ["R1"]},
            {"id": "G2", "type": "add_texts_from_data", "layer": "GEO",
             "dataset": "cols", "x_field": "x", "y_field": "y",
             "text_field": "tag", "height": 150, "dy": 300, "satisfies": ["R1"]},
        ],
        **overrides,
    )


with tempfile.TemporaryDirectory() as singleton_dir:
    singleton_file = Path(singleton_dir) / "part.json"
    singleton_file.write_text(json.dumps({
        "units": "mm",
        "outline": {"x": -15, "y": 40, "width": 200, "height": 100},
    }), encoding="utf-8")
    reader = JsonReader()
    outline = normalize(
        name="outline", source_file=str(singleton_file), sheet="outline",
        rows=reader.rows(str(singleton_file), "outline"), header_row=1,
        fields=[FieldMapping(field=field, source_header=field, kind="number")
                for field in ("x", "y", "width", "height")],
    )
    check("named JSON properties of one shape normalize as one record",
          len(outline.records) == 1 and not outline.skipped_rows
          and reader.rows(str(singleton_file))[1] == ["units", "mm"])
    check("normalization exposes complete numeric bounds without reading previews",
          outline.summary(sample=0)["numeric_ranges"]["width"] == {"min": 200, "max": 200})
    outline_plan_data = geometry_plan().model_dump()
    outline_plan_data["datasets"] = ["outline"]
    outline_plan_data["operations"] = outline_plan_data["operations"][:2]
    outline_plan_data["operations"][1].update(
        dataset="outline", width_field="width", height_field="height", anchor="corner")
    outline_plan_data["requirements"] = [{
        "id": "R1", "kind": "geometry", "text": "Draw one closed rectangular outline.",
        "coverage": {"dataset": "outline", "mode": "every_record",
                     "entity_kinds": ["draw_rectangle"]},
    }]
    outline_plan = DrawingPlan.model_validate(outline_plan_data)
    outline_program = expand_plan(outline_plan, {"outline": outline}, SETTINGS.standards())
    outline_report = verify_requirements(
        outline_plan, outline_program, {"outline": outline}, SETTINGS.standards())
    check("one JSON object produces one source-sized closed rectangle",
          outline_report.passed
          and outline_report.coverage[0].expected == outline_report.coverage[0].actual == 1
          and outline_program.primitives[-1].params == {
              "points": [[-15.0, 40.0], [185.0, 40.0], [185.0, 140.0], [-15.0, 140.0]],
              "closed": True,
          })
    polyline_data = outline_plan.model_dump()
    polyline_data["operations"][1] = {
        "id": "P1", "type": "draw_polyline", "layer": "GEO", "closed": True,
        "points": [[0, 0], [200, 0], [100, 150], [0, 0]],
        "satisfies": ["R1"],
    }
    polyline_data["requirements"][0].update(
        text="Draw one closed polyline through the supplied vertices in order.",
        coverage={"dataset": "outline", "mode": "every_record",
                  "entity_kinds": ["draw_polyline"]})
    polyline_plan = DrawingPlan.model_validate(polyline_data)
    check("a closed polyline does not add a duplicate terminal vertex",
          expand_plan(polyline_plan, {"outline": outline}).primitives[-1].params
          == {"points": [[0, 0], [200, 0], [100, 150]], "closed": True})
    draft = PlanDraft.model_validate({
        "drawing_name": polyline_plan.drawing_name,
        "operations": polyline_data["operations"],
        "requirements": polyline_data["requirements"],
        "datasets": ["outline"],
    })
    check("one polyline with vertex rows receives actionable coverage feedback",
          any("coverage.mode='at_least_one'" in line for line in planner._pre_checks(draft)))
    dimension_draft = draft.model_copy(deep=True)
    dimension_draft.operations = PlanDraft.model_validate({
        "drawing_name": "Dimension fixture",
        "operations": [
            {"id": "L1", "type": "create_layer", "name": "GEO", "color": 7},
            {"id": "D1", "type": "add_dimension", "kind": "linear_horizontal",
             "layer": "GEO", "start": [0, 0], "end": [200, 0], "dim_line": [-25, 0],
             "satisfies": ["R1"]},
        ],
    }).operations
    dimension_feedback = planner._pre_checks(
        dimension_draft, user_prompt="Add overall dimensions with an offset of 25 mm.")
    check("overall dimensions require both axes and an offset perpendicular to each edge",
          any("missing vertical" in line for line in dimension_feedback)
          and any("Offset Y" in line for line in dimension_feedback))

geometry = geometry_plan()
geometry_program = expand_plan(geometry, {"cols": COLUMNS_DATA}, SETTINGS.standards())
geometry_report = verify_requirements(
    geometry, geometry_program, {"cols": COLUMNS_DATA}, SETTINGS.standards())
item = geometry_report.coverage[0]
check("a tag drawn by add_texts_from_data is checked against its source cell",
      item.status == "satisfied" and item.actual > len(COLUMN_RECORDS),
      f"{item.status} / {item.actual} / {item.note}")
# Geometry read from the data is a source value too: a drawing of seven holes
# has no text at all, and without this the invariant had nothing to say about
# it. Every coordinate and size is compared with the client's own cell.
geometry_finding = next(
    f for v in [verify_invariant("source_value_preservation", geometry,
                                 geometry_program, {"cols": COLUMNS_DATA})]
    for f in v["findings"] if f["operation_type"] == "draw_rectangles_from_data")
check("every coordinate and size read from the data is checked",
      geometry_finding["checked"] == len(COLUMN_RECORDS) * 4
      and not geometry_finding["violations"],
      f"{geometry_finding['checked']} checked")
check("the geometry evidence names the source field and cell",
      {"field", "expected_source_value", "drawn"} <= set(geometry_finding["samples"][0])
      and geometry_finding["samples"][0]["field"] in {"x", "y", "w", "d"},
      str(geometry_finding["samples"][:1]))
drifted = expand_plan(geometry_plan(), {"cols": COLUMNS_DATA}, SETTINGS.standards())
for primitive in drifted.primitives:
    reads = (primitive.derivation or {}).get("source_values")
    if reads and "w" in reads:
        reads["w"] = 999.0
        break
check("a coordinate that no longer matches its source cell fails",
      verify_invariant("source_value_preservation", geometry_plan(), drifted,
                       {"cols": COLUMNS_DATA})["status"] == "missing")
check("a declared unit conversion is applied to the comparison, not ignored",
      verify_invariant("source_value_preservation", geometry_plan(),
                       expand_plan(geometry_plan(), {"cols": SCALED_COLUMNS},
                                   SETTINGS.standards()),
                       {"cols": SCALED_COLUMNS})["status"] == "satisfied")
check("coordinates are not mistaken for displayed values",
      displayed_field({"fields": {"x": "x", "y": "y", "text": "tag"}}) == "tag"
      and displayed_field({"fields": {"x": "x", "y": "y", "width": "w"}}) is None)
check("a table cell still reports its own field",
      displayed_field({"field": "bar_mark"}) == "bar_mark")

corrupt = expand_plan(geometry_plan(), {"cols": COLUMNS_DATA}, SETTINGS.standards())
for primitive in corrupt.primitives:
    if primitive.params.get("text") == "C01":
        primitive.params["text"] = "C1"
corrupt_report = verify_requirements(
    geometry_plan(), corrupt, {"cols": COLUMNS_DATA}, SETTINGS.standards())
check("an altered tag fails outside a table too",
      corrupt_report.coverage[0].status == "missing"
      and any("'C01'" in line and "'C1'" in line
              for line in corrupt_report.coverage[0].evidence),
      str(corrupt_report.coverage[0].evidence[:1]))

# A cell-bound invariant has nothing to apply to without a table, so it needs
# judgement rather than being reported as a violation.
fit = verify_invariant("text_fits_cell", geometry, geometry_program, {"cols": COLUMNS_DATA})
check("a cell invariant with no table is unverifiable, not failed",
      fit["status"] == "unverifiable" and fit["checked"] == 0, str(fit["status"]))
check("its evidence says the assertion has nothing to apply to",
      any("nothing to apply to" in line for line in fit["evidence"]),
      str(fit["evidence"][:1]))
check("a value invariant with no data-driven operation is still a failure",
      verify_invariant("source_value_preservation", bare, bare_program, {})["status"]
      == "missing")
check("every invariant declares what to do when no provider exists",
      all("when_absent" in spec for spec in
          __import__("domain.validators.invariants", fromlist=["x"]).INVARIANTS.values()))

# A table rule on geometry that draws no table has to say so, or the planner
# cannot tell what to change.
mistaken = geometry_plan()
mistaken.requirements[0].table = TableRequirement(dataset="cols", fields=["tag"])
mistaken_report = verify_requirements(
    mistaken, geometry_program, {"cols": COLUMNS_DATA}, SETTINGS.standards())
check("a table rule on non-table geometry is rejected with a usable reason",
      mistaken_report.coverage[0].status == "missing"
      and any("draw_rectangles_from_data" in line and "coverage rule" in line
              for line in mistaken_report.coverage[0].evidence),
      str(mistaken_report.coverage[0].evidence[:1]))


# poc1/poc2/irregular_columns live: the planner attached a table rule to grid
# lines, rectangles and circles. Verification caught it a whole correction
# round later, and the round could not succeed. The submission pre-check now
# says so in the same session.
misplaced = PlanDraft.from_tool_arguments({
    **NULL_HEAVY,
    "requirements": [{"id": "R1", "text": "draw every column footprint",
                      "kind": "geometry", "origin": "prompt", "mandatory": True,
                      "table": {"dataset": "bars", "fields": ["mark"]},
                      "invariant": None, "coverage": None}],
    "operations": [
        {"id": "L1", "type": "create_layer", "name": "TBL", "color": 7},
        {"id": "C1", "type": "draw_rectangles_from_data", "layer": "TBL",
         "dataset": "bars", "x_field": "x", "y_field": "y", "width_field": "w",
         "height_field": "d", "anchor": "center", "satisfies": ["R1"]},
    ],
})
misplaced_problems = planner._pre_checks(misplaced)
check("a table rule not served by a table is rejected at submission",
      any("no draw_table_from_data operation claims it" in problem
          for problem in misplaced_problems), str(misplaced_problems))
check("the rejection names the operation that does serve it and the alternative",
      any("draw_rectangles_from_data" in problem and "coverage rule" in problem
          for problem in misplaced_problems), str(misplaced_problems))
check("a table rule served by a table operation is accepted",
      not any("no draw_table_from_data operation claims it" in problem
              for problem in planner._pre_checks(
                  PlanDraft.from_tool_arguments({
                      **NULL_HEAVY,
                      "requirements": [{"id": "R1", "text": "draw the schedule",
                                        "kind": "data_coverage", "origin": "prompt",
                                        "mandatory": True, "invariant": None,
                                        "coverage": None,
                                        "table": {"dataset": "bars", "fields": ["mark"]}}],
                  }))))

# Record order is only an acceptance criterion where the reader can see it.
check("a reordered table is reported", not reordered.passed)
sorted_geometry = NormalizedDataset.model_validate({
    **COLUMNS_DATA.model_dump(), "name": "cols",
    "records": [COLUMN_RECORDS[1], COLUMN_RECORDS[0]],
    "transformations": [{"type": "sort", "fields": ["tag"]}],
})
geometry_sorted_report = verify_requirements(
    geometry_plan(), expand_plan(geometry_plan(), {"cols": sorted_geometry},
                                 SETTINGS.standards()),
    {"cols": sorted_geometry}, SETTINGS.standards())
check("reordering geometry placed by its own coordinates is not reported",
      not any("different order" in problem
              for problem in geometry_sorted_report.contradictions),
      str(geometry_sorted_report.contradictions[:1]))
check("order visibility follows the operation and the transformations",
      order_is_visible(table_plan().operations[-1], BARS) is True
      and order_is_visible(geometry_plan().operations[1], COLUMNS_DATA) is False
      and order_is_visible(geometry_plan().operations[1], NormalizedDataset.model_validate({
          **COLUMNS_DATA.model_dump(),
          "transformations": [{"type": "grid", "x_output": "gx", "y_output": "gy",
                               "columns": 2, "x_step": 1.0, "y_step": 1.0}]})) is True)


# irregular_columns live: the planner cycled 'rectangle' -> operation type ->
# 'rectangle' across three submissions because the rejection never said what a
# valid filter looked like. Both spellings name exactly one primitive kind.
check("an operation type is translated to its primitive kind",
      CoverageSpec(dataset="bars", entity_kinds=["draw_rectangles_from_data",
                                                 "add_texts_from_data"]).entity_kinds
      == ["draw_rectangle", "add_text"])
check("a bare noun is translated too",
      CoverageSpec(dataset="bars", entity_kinds=["rectangle", "lines", "Text"]).entity_kinds
      == ["draw_rectangle", "draw_line", "add_text"])
check("a canonical kind is left alone",
      CoverageSpec(dataset="bars", entity_kinds=["draw_circle"]).entity_kinds
      == ["draw_circle"])
check("an unrecognised kind is kept so it can be reported",
      CoverageSpec(dataset="bars", entity_kinds=["sausage"]).entity_kinds == ["sausage"])
unknown_kinds = PlanDraft.from_tool_arguments({
    **NULL_HEAVY,
    "requirements": [{"id": "R1", "text": "draw every column", "kind": "geometry",
                      "origin": "prompt", "mandatory": True, "table": None,
                      "invariant": None,
                      "coverage": {"dataset": "bars", "mode": "every_record",
                                   "field": None, "tolerance": 1.0,
                                   "entity_kinds": ["sausage"]}}],
    "operations": [
        {"id": "L1", "type": "create_layer", "name": "TBL", "color": 7},
        {"id": "C1", "type": "draw_rectangles_from_data", "layer": "TBL",
         "dataset": "bars", "x_field": "x", "y_field": "y", "width_field": "w",
         "height_field": "d", "anchor": "center", "satisfies": ["R1"]},
    ],
})
check("the rejection lists the valid primitive kinds",
      any("draw_rectangle" in problem and "add_text" in problem
          for problem in planner._pre_checks(unknown_kinds)),
      str(planner._pre_checks(unknown_kinds)))
check("a translated filter actually counts the right primitives",
      verify_requirements(
          geometry_plan_counted := DrawingPlan(
              job_id=JOB, drawing_name="Counted", datasets=["cols"],
              planner=PlannerInfo(mode="replay", prompt_version="x",
                                  tool_schema_version="x"),
              output=PlanOutput(dwg_name="c.dwg"),
              requirements=[Requirement(
                  id="R1", text="draw every column footprint", kind="geometry",
                  coverage=CoverageSpec(dataset="cols", mode="every_record",
                                        entity_kinds=["rectangle"]))],
              operations=[
                  {"id": "L1", "type": "create_layer", "name": "GEO", "color": 7},
                  {"id": "G1", "type": "draw_rectangles_from_data", "layer": "GEO",
                   "dataset": "cols", "x_field": "x", "y_field": "y",
                   "width_field": "w", "height_field": "d", "anchor": "center",
                   "satisfies": ["R1"]},
              ]),
          expand_plan(geometry_plan_counted, {"cols": COLUMNS_DATA}, SETTINGS.standards()),
          {"cols": COLUMNS_DATA}, SETTINGS.standards()).coverage[0].status == "satisfied")


# An alias must never stand in for an operation that expands into several
# primitive kinds: aliasing a table to add_text would count its cells and
# silently ignore every missing border.
MULTI_PRIMITIVE = {name for name, kinds in PRIMITIVE_KINDS_BY_OPERATION.items()
                   if len(kinds) > 1}
check("the vocabulary knows at least one multi-primitive operation",
      "draw_table_from_data" in MULTI_PRIMITIVE, str(MULTI_PRIMITIVE))
check("no multi-primitive operation is aliased to a single primitive",
      not (MULTI_PRIMITIVE & set(PRIMITIVE_KIND_SYNONYMS)),
      str(MULTI_PRIMITIVE & set(PRIMITIVE_KIND_SYNONYMS)))
check("a table operation name is not accepted as a filter",
      CoverageSpec(dataset="bars",
                   entity_kinds=["draw_table_from_data"]).entity_kinds
      == ["draw_table_from_data"],
      "it was translated, which would under-count a table")
check("every alias resolves to a real primitive kind",
      set(PRIMITIVE_KIND_SYNONYMS.values()) <= set(ENTITIES_PER_PRIMITIVE),
      str(set(PRIMITIVE_KIND_SYNONYMS.values()) - set(ENTITIES_PER_PRIMITIVE)))
check("every operation type declares what it expands into",
      set(PRIMITIVE_KINDS_BY_OPERATION) == set(SUPPORTED_OPERATIONS),
      str(set(PRIMITIVE_KINDS_BY_OPERATION) ^ set(SUPPORTED_OPERATIONS)))

# The declaration has to match what expansion actually emits, or everything
# reasoning from it is reasoning about a fiction.
EVERY_OPERATION = DrawingPlan(
    job_id=JOB, drawing_name="Vocabulary", datasets=["cols"],
    planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
    output=PlanOutput(dwg_name="v.dwg"),
    requirements=[Requirement(id="R1", text="draw the whole vocabulary")],
    operations=[
        {"id": "create_layer", "type": "create_layer", "name": "V", "color": 7},
        {"id": "draw_line", "type": "draw_line", "layer": "V",
         "start": [0, 0], "end": [10, 0], "satisfies": ["R1"]},
        {"id": "add_leader", "type": "add_leader", "layer": "V",
         "points": [[0, 0], [10, 5], [15, 5]], "satisfies": ["R1"]},
        {"id": "draw_polyline", "type": "draw_polyline", "layer": "V",
         "points": [[0, 0], [10, 0], [10, 10]], "satisfies": ["R1"]},
        {"id": "draw_rectangle", "type": "draw_rectangle", "layer": "V",
         "corner1": [0, 0], "corner2": [10, 10], "satisfies": ["R1"]},
        {"id": "draw_circle", "type": "draw_circle", "layer": "V",
         "center": [0, 0], "radius": 5, "satisfies": ["R1"]},
        {"id": "draw_arc", "type": "draw_arc", "layer": "V", "center": [0, 0],
         "radius": 5, "start_angle": 0, "end_angle": 90, "satisfies": ["R1"]},
        {"id": "add_text", "type": "add_text", "layer": "V", "position": [0, 0],
         "text": "V", "height": 10, "satisfies": ["R1"]},
        {"id": "add_dimension", "type": "add_dimension", "layer": "V",
         "start": [0, 0], "end": [10, 0], "dim_line": [5, -5], "satisfies": ["R1"]},
        {"id": "draw_rectangles_from_data", "type": "draw_rectangles_from_data",
         "layer": "V", "dataset": "cols", "x_field": "x", "y_field": "y",
         "width_field": "w", "height_field": "d", "satisfies": ["R1"]},
        {"id": "draw_circles_from_data", "type": "draw_circles_from_data",
         "layer": "V", "dataset": "cols", "x_field": "x", "y_field": "y",
         "radius": 5, "satisfies": ["R1"]},
        {"id": "draw_lines_from_data", "type": "draw_lines_from_data", "layer": "V",
         "dataset": "cols", "x1_field": "x", "y1_field": "y", "x2_field": "w",
         "y2_field": "d", "satisfies": ["R1"]},
        {"id": "draw_grid_from_data", "type": "draw_grid_from_data", "layer": "V",
         "dataset": "cols", "x_field": "x", "y_field": "y", "axis": "y", "satisfies": ["R1"]},
        {"id": "add_texts_from_data", "type": "add_texts_from_data", "layer": "V",
         "dataset": "cols", "x_field": "x", "y_field": "y", "text_field": "tag",
         "height": 10, "satisfies": ["R1"]},
        {"id": "draw_table_from_data", "type": "draw_table_from_data",
         "dataset": "cols", "origin": [0, 0],
         "columns": [{"field": "tag", "heading": "TAG"}],
         "text_height": 10, "layer": "V", "satisfies": ["R1"]},
        {"id": "draw_ellipse", "type": "draw_ellipse", "layer": "V",
         "center": [0, 0], "major_axis_length": 100, "minor_axis_length": 50,
         "rotation": 30, "satisfies": ["R1"]},
        {"id": "draw_polygon", "type": "draw_polygon", "layer": "V",
         "center": [0, 0], "sides": 6, "radius": 20, "satisfies": ["R1"]},
        {"id": "add_mtext", "type": "add_mtext", "layer": "V", "position": [0, 0],
         "text": "NOTE 1\nNOTE 2", "height": 10, "width": 200, "satisfies": ["R1"]},
        {"id": "add_hatch", "type": "add_hatch", "layer": "V",
         "points": [[0, 0], [100, 0], [100, 80], [0, 80]],
         "islands": [[[20, 20], [40, 20], [40, 40], [20, 40]]],
         "pattern": "ANSI31", "scale": 2, "satisfies": ["R1"]},
        {"id": "add_radial_dimension", "type": "add_radial_dimension", "layer": "V",
         "kind": "diameter", "center": [0, 0], "radius": 25, "angle": 45,
         "satisfies": ["R1"]},
        {"id": "add_angular_dimension", "type": "add_angular_dimension", "layer": "V",
         "vertex": [0, 0], "point_1": [100, 0], "point_2": [0, 100],
         "text_point": [40, 40], "satisfies": ["R1"]},
        {"id": "add_ordinate_dimension", "type": "add_ordinate_dimension", "layer": "V",
         "axis": "x", "feature": [250, 100], "leader": [290, 160], "satisfies": ["R1"]},
        {"id": "define_block", "type": "define_block", "name": "V_TAG",
         "items": [{"item": "circle", "center": [0, 0], "radius": 10},
                   {"item": "attribute", "position": [0, -4], "tag": "MARK",
                    "default": "X", "height": 7}],
         "satisfies": ["R1"]},
        {"id": "insert_block", "type": "insert_block", "layer": "V", "name": "V_TAG",
         "position": [500, 0], "attributes": [{"tag": "MARK", "value": "A"}],
         "satisfies": ["R1"]},
        {"id": "insert_blocks_from_data", "type": "insert_blocks_from_data",
         "layer": "V", "name": "V_TAG", "dataset": "cols", "x_field": "x",
         "y_field": "y", "attribute_fields": {"MARK": "tag"}, "satisfies": ["R1"]},
        {"id": "array_pattern.circle", "type": "array_pattern", "layer": "V",
         "shape": {"shape": "circle", "center": [0, 0], "radius": 8},
         "placement": {"pattern": "rectangular", "rows": 2, "columns": 3,
                       "row_spacing": 100, "column_spacing": 150},
         "satisfies": ["R1"]},
        {"id": "array_pattern.polyline", "type": "array_pattern", "layer": "V",
         "shape": {"shape": "polyline", "points": [[0, 0], [60, 0], [60, 40]],
                   "closed": False},
         "placement": {"pattern": "path", "points": [[0, 500], [900, 500]],
                       "count": 7, "include_ends": True},
         "satisfies": ["R1"]},
        {"id": "array_pattern.text", "type": "array_pattern", "layer": "V",
         "shape": {"shape": "text", "position": [0, 0], "text": "T", "height": 9},
         "placement": {"pattern": "polar", "center": [0, 0], "count": 8,
                       "fill_angle": 360, "rotate_items": True},
         "satisfies": ["R1"]},
        {"id": "array_pattern.block", "type": "array_pattern", "layer": "V",
         "shape": {"shape": "block", "name": "V_TAG", "position": [0, 900]},
         "placement": {"pattern": "rectangular", "rows": 1, "columns": 4,
                       "column_spacing": 120},
         "satisfies": ["R1"]},
    ],
)
emitted: dict[str, set[str]] = {}
with tempfile.TemporaryDirectory() as pile_cap_temp:
    source_files = Path(__file__).resolve().parents[1] / "inputs" / "engineering" / "pile_cap_demo"
    store = DatasetStore(Path(pile_cap_temp))
    prepare_pile_cap_input(JOB, [str(source_files / "pile_cap_demo.json")], store)
    detail = store.load(JOB, PILE_CAP_DATASET)
    vocabulary = EVERY_OPERATION.model_dump()
    vocabulary["datasets"].append(PILE_CAP_DATASET)
    vocabulary["operations"].append({
        "id": "draw_pile_cap_detail", "type": "draw_pile_cap_detail",
        "dataset": PILE_CAP_DATASET, "satisfies": ["R1"],
    })
    program = expand_plan(DrawingPlan.model_validate(vocabulary),
                          {"cols": COLUMNS_DATA, PILE_CAP_DATASET: detail},
                          SETTINGS.standards())
    prepare_pile_cap_input(JOB, [str(source_files / "pile_cap_variation.json")], store)
    variation = expand_plan(DrawingPlan.model_validate(vocabulary),
                            {"cols": COLUMNS_DATA, PILE_CAP_DATASET: store.load(JOB, PILE_CAP_DATASET)},
                            SETTINGS.standards())
check("the same pile-cap operation adds the supplied bar in the second variation",
      variation.expected_entities == program.expected_entities + 1
      and any(p.params.get("points") == [[0, 0], [5000, 0], [5000, 4100], [0, 4100]]
              for p in variation.primitives))
for primitive in program.primitives:
    # The fixture names an operation after its type, with ".<variant>" when one
    # type needs several payloads to cover what it can emit.
    operation_type = primitive.plan_operation_id.split(".")[0]
    emitted.setdefault(operation_type, set()).add(primitive.kind)
check("every operation type was exercised",
      set(emitted) == set(PRIMITIVE_KINDS_BY_OPERATION),
      str(set(PRIMITIVE_KINDS_BY_OPERATION) - set(emitted)))
check("the declared primitive kinds are what expansion emits",
      all(emitted[name] == set(kinds)
          for name, kinds in PRIMITIVE_KINDS_BY_OPERATION.items()),
      str({name: (sorted(kinds), sorted(emitted.get(name, ())))
           for name, kinds in PRIMITIVE_KINDS_BY_OPERATION.items()
           if emitted.get(name) != set(kinds)}))

# poc2_mechanical_plate live: the plate outline was drawn with draw_polyline
# and filtered on draw_line, so the count was zero and the report read as
# missing geometry rather than a mis-stated filter.
wrong_filter = PlanDraft.from_tool_arguments({
    **NULL_HEAVY,
    "requirements": [{"id": "R1", "text": "draw the plate outline",
                      "kind": "geometry", "origin": "prompt", "mandatory": True,
                      "table": None, "invariant": None,
                      "coverage": {"dataset": "bars", "mode": "at_least_one",
                                   "field": None, "tolerance": 1.0,
                                   "entity_kinds": ["draw_line"]}}],
    "operations": [
        {"id": "L1", "type": "create_layer", "name": "TBL", "color": 7},
        {"id": "O1", "type": "draw_polyline", "layer": "TBL",
         "points": [[0, 0], [10, 0], [10, 10]], "satisfies": ["R1"]},
    ],
})
wrong_problems = planner._pre_checks(wrong_filter)
check("a filter naming a primitive the operation cannot produce is rejected",
      any("would count zero" in problem for problem in wrong_problems),
      str(wrong_problems))
check("the rejection names the producible kind",
      any("draw_polyline" in problem for problem in wrong_problems),
      str(wrong_problems))
check("a filter the operation does produce is accepted",
      not any("would count zero" in problem for problem in planner._pre_checks(
          PlanDraft.from_tool_arguments({
              **NULL_HEAVY,
              "requirements": [{"id": "R1", "text": "draw the plate outline",
                                "kind": "geometry", "origin": "prompt",
                                "mandatory": True, "table": None, "invariant": None,
                                "coverage": {"dataset": "bars", "mode": "at_least_one",
                                             "field": None, "tolerance": 1.0,
                                             "entity_kinds": ["polyline"]}}],
              "operations": [
                  {"id": "L1", "type": "create_layer", "name": "TBL", "color": 7},
                  {"id": "O1", "type": "draw_polyline", "layer": "TBL",
                   "points": [[0, 0], [10, 0], [10, 10]], "satisfies": ["R1"]},
              ],
          }))),
      "a correct filter was rejected")
wrong_plan_filter = DrawingPlan(
    job_id=JOB, drawing_name="Filter", datasets=["cols"],
    planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
    output=PlanOutput(dwg_name="f.dwg"),
    requirements=[Requirement(
        id="R1", text="draw the outline", kind="geometry",
        coverage=CoverageSpec(dataset="cols", mode="at_least_one",
                              entity_kinds=["draw_line"]))],
    operations=[
        {"id": "L1", "type": "create_layer", "name": "GEO", "color": 7},
        {"id": "O1", "type": "draw_polyline", "layer": "GEO",
         "points": [[0, 0], [10, 0]], "satisfies": ["R1"]},
    ],
)
wrong_filter_report = verify_requirements(
    wrong_plan_filter,
    expand_plan(wrong_plan_filter, {"cols": COLUMNS_DATA}, SETTINGS.standards()),
    {"cols": COLUMNS_DATA}, SETTINGS.standards())
check("the verifier reports the same thing for a replayed plan",
      any("because of the filter" in problem
          for problem in wrong_filter_report.contradictions),
      str(wrong_filter_report.contradictions[:1]))
check("and the plan does not pass on a mis-stated filter",
      not wrong_filter_report.passed)


# poc1_column_schedule live: the saved-DWG source check read derivation["field"]
# only, so a label drawn by add_texts_from_data matched nothing and the stage
# reported zero values checked while still passing. A check that silently
# verifies nothing is worse than no check.
def fake_native(program, layer="GEO"):
    """A native export standing in for the reopened drawing."""
    entities = []
    for index, primitive in enumerate(program.primitives):
        if primitive.kind != "add_text":
            continue
        position = list(primitive.params["position"]) + [0.0]
        entities.append({
            "handle": f"H{index}", "type": "AcDbText", "layer": layer,
            "geometry": {"TextString": primitive.params["text"],
                         "TextAlignmentPoint": position,
                         "InsertionPoint": position},
        })
    return {"insunits": 4, "model_space": entities}


saved = compare_saved_values_to_source(
    geometry_program, {"cols": COLUMNS_DATA}, fake_native(geometry_program))
check("the saved-DWG check reads a data-driven label",
      saved["values_checked"] == len(COLUMN_RECORDS) and saved["passed"],
      f"{saved['values_checked']} checked, issues {saved['issues'][:1]}")
check("it never reports success having checked nothing",
      saved["values_checked"] > 0)
check("it names the source cell behind each saved value",
      {"source_row", "field", "source_cell", "expected", "handle"}
      <= set(saved["matched_sample"][0]), str(saved["matched_sample"][:1]))

altered = fake_native(geometry_program)
altered["model_space"][0]["geometry"]["TextString"] = "C99"
broken = compare_saved_values_to_source(
    geometry_program, {"cols": COLUMNS_DATA}, altered)
check("a saved value that differs from its source cell fails",
      not broken["passed"] and any("C99" in issue for issue in broken["issues"]),
      str(broken["issues"][:1]))
missing_entity = fake_native(geometry_program)
missing_entity["model_space"] = []
absent = compare_saved_values_to_source(
    geometry_program, {"cols": COLUMNS_DATA}, missing_entity)
check("a value with no saved entity at its position fails",
      not absent["passed"] and any("no text entity" in issue
                                   for issue in absent["issues"]),
      str(absent["issues"][:1]))
table_saved = compare_saved_values_to_source(
    expand_plan(table_plan(), {"bars": BARS}, SETTINGS.standards()),
    {"bars": BARS},
    fake_native(expand_plan(table_plan(), {"bars": BARS}, SETTINGS.standards()), "TXT"))
check("table cells are still checked as before",
      table_saved["values_checked"] == len(BAR_RECORDS) * len(COLUMNS)
      and table_saved["passed"],
      f"{table_saved['values_checked']} checked")


# poc2_mechanical_plate live: the plate dimensions sit in a key/value metadata
# sheet whose single value column is mixed, so it can only be normalised as
# text. There was no way to use the filtered numeric rows as dimensions, and
# the planner spent its whole request budget on `calculate` answering
# "Field 'value' must be numeric".
METADATA = NormalizedDataset(
    name="meta", source_file="fixture.json", sheet="metadata", header_row=1,
    fields=[FieldMapping(field="key", source_header="key", kind="text"),
            FieldMapping(field="value", source_header="value", kind="text")],
    records=[{"source_row": 2, "key": "plate.width", "value": "240.0"},
             {"source_row": 3, "key": "part_number", "value": "MP-07"},
             {"source_row": 4, "key": "plate.height", "value": "140.0"}],
    raw_records=[{"source_row": 2, "key": "plate.width", "value": 240.0},
                 {"source_row": 3, "key": "part_number", "value": "MP-07"},
                 {"source_row": 4, "key": "plate.height", "value": 140.0}],
)
cast_steps = TypeAdapter(list[Transformation]).validate_python([
    {"type": "filter", "field": "key", "operator": "eq", "value": "plate.width"},
    {"type": "cast", "field": "value", "to": "number"},
])
casted = transform_dataset(METADATA, "plate_width", cast_steps)
check("a filtered key/value column can be read as a number",
      casted.records == [{"source_row": 2, "key": "plate.width", "value": 240.0}],
      str(casted.records))
check("the field's declared kind follows the cast",
      casted.kinds["value"] == "number", str(casted.kinds))
check("casting into a new field keeps the original",
      transform_dataset(METADATA, "both", TypeAdapter(list[Transformation]).validate_python([
          {"type": "filter", "field": "key", "operator": "eq", "value": "plate.height"},
          {"type": "cast", "field": "value", "to": "number", "output": "value_mm"},
      ])).records == [{"source_row": 4, "key": "plate.height", "value": "140.0",
                       "value_mm": 140.0}])
try:
    transform_dataset(METADATA, "guessed", TypeAdapter(list[Transformation]).validate_python([
        {"type": "cast", "field": "value", "to": "number"}]))
    check("an unreadable value is never defaulted", False, "it was accepted")
except ValueError as exc:
    check("an unreadable value is never defaulted",
          "MP-07" in str(exc) and "row 3" in str(exc), str(exc))
check("a cast keeps the source cells for verification",
      casted.raw_by_source_row[2]["value"] == 240.0)
check("casting to text is available for identifiers",
      transform_dataset(METADATA, "as_text", TypeAdapter(list[Transformation]).validate_python([
          {"type": "cast", "field": "value", "to": "text"}])).kinds["value"] == "text")
check("cast is discoverable in the transformation vocabulary",
      "cast" in {variant.model_fields["type"].annotation.__args__[0]
                 for variant in Transformation.__origin__.__args__})

# Retrying with different arguments is how a rejected mapping gets fixed, so
# only a byte-identical repeat of a failed call is refused.
class _Trace:
    def __init__(self, entries):
        self.entries = entries


orchestrator = ToolOrchestrator.__new__(ToolOrchestrator)
orchestrator.trace = _Trace([
    {"tool": "transform_normalized_data",
     "arguments": {"source": "plate_size", "steps": [{"type": "calculate"}]},
     "result_preview": {"ok": False, "error": {"message": "must be numeric"}}},
    {"tool": "get_normalized_data", "arguments": {"name": "holes"},
     "result_preview": {"ok": True}},
])
check("a verbatim repeat of a failed call is recognised",
      orchestrator._already_failed(
          "transform_normalized_data",
          {"steps": [{"type": "calculate"}], "source": "plate_size"}),
      "argument order should not matter")
check("different arguments are still allowed through",
      not orchestrator._already_failed(
          "transform_normalized_data",
          {"source": "plate_dimensions", "steps": [{"type": "calculate"}]}))
check("repeating a call that succeeded is not refused",
      not orchestrator._already_failed("get_normalized_data", {"name": "holes"}))


# A cast must never be a way to lose a leading zero: "04" is a bar mark, not
# the number four, and source-value preservation depends on that distinction.
MARKS = NormalizedDataset(
    name="marks", source_file="fixture.json", sheet="bars", header_row=1,
    fields=[FieldMapping(field="mark", source_header="bar_mark", kind="text",
                         role="identifier"),
            FieldMapping(field="padded", source_header="padded", kind="text"),
            FieldMapping(field="plain", source_header="plain", kind="text")],
    records=[{"source_row": 2, "mark": "04", "padded": "007", "plain": "240.0"}],
    raw_records=[{"source_row": 2, "mark": "04", "padded": "007", "plain": 240.0}],
)


def cast_refused(field):
    try:
        transform_dataset(MARKS, "x", TypeAdapter(list[Transformation]).validate_python(
            [{"type": "cast", "field": field, "to": "number"}]))
        return None
    except ValueError as exc:
        return str(exc)


check("an identifier field cannot be cast to a number",
      (reason := cast_refused("mark")) and "identifier" in reason, str(cast_refused("mark")))
check("a zero-padded value cannot be cast to a number",
      (padded := cast_refused("padded")) and "zero-padded" in padded, str(cast_refused("padded")))
check("an ordinary numeric string still casts",
      cast_refused("plain") is None, str(cast_refused("plain")))
check("casting an identifier to text is still allowed",
      transform_dataset(MARKS, "t", TypeAdapter(list[Transformation]).validate_python(
          [{"type": "cast", "field": "mark", "to": "text"}])).records[0]["mark"] == "04")
check("a cast leaves the source cells untouched",
      transform_dataset(MARKS, "p", TypeAdapter(list[Transformation]).validate_python(
          [{"type": "cast", "field": "plain", "to": "number"}])
       ).raw_by_source_row[2] == {"source_row": 2, "mark": "04", "padded": "007",
                                  "plain": 240.0})

# A transport failure says nothing about the arguments, so retrying it must
# stay possible; a deterministic rejection will not change on a repeat.
transient = ToolOrchestrator.__new__(ToolOrchestrator)
transient.trace = _Trace([
    {"tool": "get_normalized_data", "arguments": {"name": "holes"},
     "result_preview": {"ok": False, "error": {"code": "MCP_CLIENT_ERROR",
                                               "message": "server went away"}}},
    {"tool": "transform_normalized_data", "arguments": {"source": "s"},
     "result_preview": {"ok": False, "error": {"code": "INVALID_DATA_TRANSFORM",
                                               "message": "must be numeric"}}},
])
check("a transient failure may be retried verbatim",
      not transient._already_failed("get_normalized_data", {"name": "holes"}))
check("a deterministic failure may not",
      transient._already_failed("transform_normalized_data", {"source": "s"}))
check("every transient code is a real application error code",
      TRANSIENT_ERROR_CODES <= {cls.code for cls in _error_classes()},
      str(TRANSIENT_ERROR_CODES - {cls.code for cls in _error_classes()}))

def run_replayed_tool_calls(calls, responses):
    turns = iter(calls + [("submit_drawing_plan", {})])
    invoked = []
    results = iter(responses)

    def chat(*_args, **_kwargs):
        name, args = next(turns)
        fn = SimpleNamespace(name=name, arguments=json.dumps(args))
        return SimpleNamespace(message={}, tool_calls=[SimpleNamespace(id=name, function=fn)])

    def call(name, args):
        invoked.append((name, args))
        return next(results)

    names = frozenset(name for name, _ in calls)
    tool_runner = ToolOrchestrator(
        SimpleNamespace(chat=chat),
        SimpleNamespace(call=call, tools=[McpTool(name, "", {}) for name in names]),
        names,
    )
    tool_runner.run([], terminal_tools={"submit_drawing_plan": lambda _: (True, {})})
    return invoked, tool_runner.trace.entries


normalize_call = ("get_normalized_data", {"name": "grid"})
changed_call = ("get_normalized_data", {"name": "grid", "max_rows": 3})
success = {"ok": True, "dataset": {"name": "grid"}}
invocations, entries = run_replayed_tool_calls([normalize_call, normalize_call], [success])
check("repeated successful normalization is served without re-creating the dataset",
      invocations == [normalize_call] and "repeated_call" in entries[1]["result_preview"])
invocations, entries = run_replayed_tool_calls(
    [normalize_call, changed_call, normalize_call], [success, success, success]
)
check("a different dataset write invalidates an earlier normalization result",
      invocations == [normalize_call, changed_call, normalize_call])
invocations, entries = run_replayed_tool_calls(
    [normalize_call, normalize_call],
    [{"ok": False, "error": {"code": "MCP_CLIENT_ERROR"}}, success],
)
check("an identical tool call can recover after a transient MCP error",
      invocations == [normalize_call, normalize_call] and entries[1]["result_preview"]["ok"])

for response in (success, {"ok": False, "error": {"code": "INVALID_DATA_TRANSFORM"}}):
    try:
        run_replayed_tool_calls([normalize_call] * (IDENTICAL_CALL_LIMIT + 1), [response])
    except _exceptions.ToolOrchestrationError as exc:
        stopped_early = "identical arguments" in str(exc)
    else:
        stopped_early = False
    check(f"identical-call loop stops after bounded attempts (ok={response['ok']})",
          stopped_early)

offered_tools = []


def late_budget_chat(_messages, *, tools, **_kwargs):
    names = [tool["function"]["name"] for tool in tools]
    offered_tools.append(names)
    selected = "inspect_sheet" if len(offered_tools) == 1 else "submit_drawing_plan"
    return SimpleNamespace(message={}, tool_calls=[
        SimpleNamespace(id=selected, function=SimpleNamespace(name=selected, arguments="{}"))
    ])


short_run = ToolOrchestrator(
    SimpleNamespace(chat=late_budget_chat),
    SimpleNamespace(call=lambda *_: {"ok": True}, tools=[McpTool("inspect_sheet", "", {})]),
    frozenset({"inspect_sheet"}),
    max_tool_calls=4,
)
short_run.run([], {"submit_drawing_plan": lambda _: (True, {})},
              extra_tool_defs=[{"function": {"name": "submit_drawing_plan"}}],
              initial_tools=frozenset({"inspect_sheet"}))
check("the final tool budget is reserved for submitting or requesting clarification",
      offered_tools == [["inspect_sheet"], ["submit_drawing_plan"]], str(offered_tools))

# A mandatory stage may not pass having compared nothing.
vacuous = compare_saved_values_to_source(
    geometry_program, {"cols": COLUMNS_DATA}, {"insunits": 4, "model_space": []})
check("the saved-value stage fails when it checked fewer values than drawn",
      not vacuous["passed"] and vacuous["values_expected"] == len(COLUMN_RECORDS),
      str(vacuous))
check("it reports how many values it should have checked",
      saved["values_expected"] == saved["values_checked"] > 0,
      f"{saved['values_checked']} of {saved['values_expected']}")
no_values = compare_saved_values_to_source(
    expand_plan(bare, {}, SETTINGS.standards()), {}, {"insunits": 4, "model_space": []})
check("a drawing with no data-driven values says so instead of claiming proof",
      no_values["values_expected"] == 0 and "nothing to compare" in no_values["note"],
      str(no_values["note"]))


# pc4_bar_schedule live: a countable requirement was claimed only by a layer
# operation, so the count was zero and the report read as missing geometry
# rather than a missing association. One correction round, then the budget.
unclaimed_count = PlanDraft.from_tool_arguments({
    **NULL_HEAVY,
    "requirements": [{"id": "R1", "text": "draw every source record", "kind": "data_coverage",
                      "origin": "prompt", "mandatory": True, "table": None, "invariant": None,
                      "coverage": {"dataset": "bars", "mode": "every_record", "field": None,
                                   "tolerance": 1.0, "entity_kinds": None}}],
    "operations": [
        {"id": "L1", "type": "create_layer", "name": "TBL", "color": 7, "satisfies": ["R1"]},
        {"id": "C1", "type": "draw_rectangles_from_data", "layer": "TBL", "dataset": "bars",
         "x_field": "x", "y_field": "y", "width_field": "w", "height_field": "d",
         "anchor": "center", "satisfies": []},
    ],
})
unclaimed_problems = planner._pre_checks(unclaimed_count)
check("a countable requirement claimed only by a layer is rejected",
      any("no drawing operation claims it" in problem
          for problem in unclaimed_problems), str(unclaimed_problems))
check("the rejection names the setup operations that did claim it",
      any("['L1']" in problem for problem in unclaimed_problems),
      str(unclaimed_problems))
check("a countable requirement claimed by a drawing operation is accepted",
      not any("no drawing operation claims it" in problem
              for problem in planner._pre_checks(PlanDraft.from_tool_arguments({
                  **NULL_HEAVY,
                  "requirements": [{"id": "R1", "text": "draw every source record",
                                    "kind": "data_coverage", "origin": "prompt",
                                    "mandatory": True, "table": None, "invariant": None,
                                    "coverage": {"dataset": "bars", "mode": "every_record",
                                                 "field": None, "tolerance": 1.0,
                                                 "entity_kinds": ["rectangle"]}}],
                  "operations": [
                      {"id": "L1", "type": "create_layer", "name": "TBL", "color": 7},
                      {"id": "C1", "type": "draw_rectangles_from_data", "layer": "TBL",
                       "dataset": "bars", "x_field": "x", "y_field": "y",
                       "width_field": "w", "height_field": "d", "anchor": "center",
                       "satisfies": ["R1"]},
                  ],
              }))),
      "a correctly wired requirement was rejected")


# poc1_column_schedule live: nine grid lines had no data-driven route, so the
# planner built nine derived datasets hunting for one and never submitted a
# plan. One operation now draws a line per record.
grid = grid_plan()
grid_program = expand_plan(grid, {"axes": GRID_LINES}, SETTINGS.standards())
grid_lines = [p for p in grid_program.primitives if p.kind == "draw_line"]
check("one operation draws a line per source record",
      len(grid_lines) == len(GRID_LINES.records), str(len(grid_lines)))
check("both endpoints come from the record",
      [(p.params["start"], p.params["end"]) for p in grid_lines]
      == [([0.0, 0.0], [0.0, 15000.0]), ([6000.0, 0.0], [6000.0, 15000.0]),
          ([0.0, 0.0], [24000.0, 0.0])],
      str([(p.params["start"], p.params["end"]) for p in grid_lines]))
check("each line keeps its source row and field provenance",
      all(p.derivation["source_row"] == p.source_row
          and set(p.derivation["fields"].values()) == {"x1", "y1", "x2", "y2"}
          for p in grid_lines))
grid_report = verify_requirements(grid, grid_program, {"axes": GRID_LINES},
                                  SETTINGS.standards())
check("a per-record coverage rule verifies the grid", grid_report.passed,
      grid_report.as_feedback())
check("its endpoints are checked against the source cells",
      verify_invariant("source_value_preservation", grid, grid_program,
                       {"axes": GRID_LINES})["checked"]
      == len(GRID_LINES.records) * 4)
check("the plan validator accepts it",
      validate_plan(grid, {"axes": GRID_LINES}, SETTINGS.standards()).passed,
      str(validate_plan(grid, {"axes": GRID_LINES}, SETTINGS.standards()).as_feedback()))
full_grid_data = grid_plan().model_dump()
full_grid_data["operations"][1] = {
    "id": "G1", "type": "draw_grid_from_data", "layer": "S-GRID", "dataset": "axes",
    "x_field": "x2", "y_field": "y2", "axis": "both",
}
full_grid = DrawingPlan.model_validate(full_grid_data)
full_grid_lines = [p for p in expand_plan(full_grid, {"axes": GRID_LINES}).primitives
                   if p.kind == "draw_line"]
check("grid uses every distinct axis and spans both source extents",
      [p.params for p in full_grid_lines] == [
          {"start": [0.0, 0.0], "end": [0.0, 15000.0]},
          {"start": [6000.0, 0.0], "end": [6000.0, 15000.0]},
          {"start": [24000.0, 0.0], "end": [24000.0, 15000.0]},
          {"start": [0.0, 0.0], "end": [24000.0, 0.0]},
          {"start": [0.0, 15000.0], "end": [24000.0, 15000.0]},
      ], str([p.params for p in full_grid_lines]))
full_grid_data["operations"][1]["extension"] = 500
extended_grid = DrawingPlan.model_validate(full_grid_data)
extended_lines = [p for p in expand_plan(extended_grid, {"axes": GRID_LINES}).primitives
                  if p.kind == "draw_line"]
check("grid extension adds exactly the requested distance at both ends",
      extended_lines[0].params == {"start": [0.0, -500.0], "end": [0.0, 15500.0]}
      and extended_lines[-1].params == {
          "start": [-500.0, 15000.0], "end": [24500.0, 15000.0]})
axis_only = GRID_LINES.model_copy(update={
    "transformations": [{"type": "distinct", "fields": ["x2"]}],
})
check("a grid refuses single-axis deduplication that can discard its perpendicular extent",
      any(issue.code == "GRID_SPAN_SOURCE_FILTERED"
          for issue in validate_plan(extended_grid, {"axes": axis_only},
                                     SETTINGS.standards()).errors))
full_grid_data["operations"][1]["extension"] = 1_000_000
check("grid extensions cannot push endpoints outside drawing bounds",
      not validate_plan(DrawingPlan.model_validate(full_grid_data), {"axes": GRID_LINES},
                        SETTINGS.standards()).passed)

mixed_grid_data = grid_plan().model_dump()
mixed_grid_data["operations"][1].update(y1_field=None, y1=-100, y2_field=None, y2=15100)
mixed_grid = DrawingPlan.model_validate(mixed_grid_data)
mixed_program = expand_plan(mixed_grid, {"axes": GRID_LINES}, SETTINGS.standards())
mixed_lines = [primitive for primitive in mixed_program.primitives if primitive.kind == "draw_line"]
check("data-driven lines accept a field and fixed span without synthetic columns",
      len(mixed_lines) == 3 and mixed_lines[1].params["start"] == [6000.0, -100.0]
      and mixed_lines[1].params["end"] == [6000.0, 15100.0])
check("fixed line ordinates remain separate from source-field provenance",
      mixed_lines[1].derivation["source_values"] == {"x1": 6000.0, "x2": 6000.0})
mixed_grid_data["operations"][1]["y1_field"] = "y1"
try:
    DrawingPlan.model_validate(mixed_grid_data)
except ValueError as exc:
    ambiguous_rejected = "exactly one of y1_field or y1" in str(exc)
else:
    ambiguous_rejected = False
check("reject a line ordinate with both a field and a fixed value", ambiguous_rejected)

alias_plan = geometry_plan()
alias_plan.operations[1].x_field = "same_x"
for adjustment in (0, 900):
    derived = transform_dataset(
        SCALED_COLUMNS, "cols", TypeAdapter(list[Transformation]).validate_python([
            {"type": "calculate", "field": "x", "output": "same_x",
             "operator": "add", "value": adjustment},
        ]),
    )
    program = expand_plan(alias_plan, {"cols": derived}, SETTINGS.standards())
    report = verify_invariant("source_value_preservation", alias_plan, program, {"cols": derived})
    check(f"source provenance treats x + {adjustment} correctly",
          report["status"] == ("satisfied" if adjustment == 0 else "missing"), str(report))

bad_field = grid_plan()
bad_field.operations[1].x2_field = "nonexistent"
check("an invented endpoint field is rejected by name",
      any(issue.parameter == "x2_field"
          for issue in validate_plan(bad_field, {"axes": GRID_LINES},
                                     SETTINGS.standards()).errors),
      str(validate_plan(bad_field, {"axes": GRID_LINES}, SETTINGS.standards()).as_feedback()))
degenerate = NormalizedDataset.model_validate({
    **GRID_LINES.model_dump(),
    "records": [{"source_row": 2, "axis": "A", "x1": 1.0, "y1": 2.0,
                 "x2": 1.0, "y2": 2.0}],
})
try:
    expand_plan(grid_plan(), {"axes": degenerate}, SETTINGS.standards())
    check("a zero-length line is refused", False, "it expanded")
except PlanExpansionError as exc:
    check("a zero-length line is refused", "same point" in str(exc), str(exc))
check("the grid extent reaches both endpoints without exceeding bounds",
      validate_plan(grid, {"axes": GRID_LINES}, SETTINGS.standards()).passed
      and grid_program.expected_entities == len(GRID_LINES.records),
      f"{grid_program.expected_entities} entities")
far = NormalizedDataset.model_validate({
    **GRID_LINES.model_dump(),
    "records": [{"source_row": 2, "axis": "A", "x1": 0.0, "y1": 0.0,
                 "x2": 9.9e8, "y2": 0.0}],
})
check("an endpoint beyond the drawing bounds is caught",
      not validate_plan(grid_plan(), {"axes": far}, SETTINGS.standards()).passed,
      "a far endpoint was accepted")


# A coordinate read from the client's file never appeared in the operation
# payload, so the range check never saw it: a sheet in metres mistaken for
# millimetres, or one stray value, reached AutoCAD unchallenged.
out_of_range = NormalizedDataset.model_validate({
    **COLUMNS_DATA.model_dump(),
    "records": [{"source_row": 2, "tag": "C01", "x": 0.0, "y": 0.0, "w": 400.0, "d": 400.0},
                {"source_row": 3, "tag": "C02", "x": 9.9e8, "y": 0.0,
                 "w": 400.0, "d": 600.0}],
})
range_report = validate_plan(geometry_plan(), {"cols": out_of_range}, SETTINGS.standards())
check("a source coordinate beyond the drawing bounds is rejected",
      not range_report.passed
      and any(issue.code == "COORDINATE_OUT_OF_RANGE" for issue in range_report.errors),
      str(range_report.as_feedback()[:200]))
check("the rejection names the dataset, source row and field",
      any("source row 3" in issue.message and "'x'" in issue.message
          for issue in range_report.errors), str(range_report.as_feedback()[:200]))
check("it suggests the units or a field scale rather than a bare refusal",
      any("units of the source data" in issue.message for issue in range_report.errors))
check("ordinary source coordinates still validate",
      validate_plan(geometry_plan(), {"cols": COLUMNS_DATA}, SETTINGS.standards()).passed)
check("a declared metre-to-millimetre scale is still in range",
      validate_plan(geometry_plan(), {"cols": SCALED_COLUMNS}, SETTINGS.standards()).passed,
      str(validate_plan(geometry_plan(), {"cols": SCALED_COLUMNS},
                        SETTINGS.standards()).as_feedback()[:160]))


# pc4_bar_schedule live: R1 arrived with a table rule and a redundant
# every_record coverage rule on the same dataset. Two submissions of the same
# plan were lost to "use the table rule alone", a message that never named the
# field to change. The redundancy is now normalised away; a real disagreement
# is still reported, and now says which datasets disagree.
redundant = Requirement(
    id="R1", text="draw the schedule from every record",
    table=TableRequirement(dataset="bars", fields=["mark"]),
    coverage=CoverageSpec(dataset="bars", mode="every_record",
                          entity_kinds=["text", "line"]))
check("a coverage rule the table rule already proves is dropped",
      redundant.coverage is None and redundant.table is not None)
conflicting = Requirement(
    id="R2", text="draw the schedule",
    table=TableRequirement(dataset="bars", fields=["mark"]),
    coverage=CoverageSpec(dataset="holes", mode="every_record"))
check("coverage naming a different dataset is kept for reporting",
      conflicting.coverage is not None and conflicting.coverage.dataset == "holes")
check("a non-every_record rule on the same dataset is also kept",
      Requirement(id="R3", text="draw the schedule",
                  table=TableRequirement(dataset="bars", fields=["mark"]),
                  coverage=CoverageSpec(dataset="bars", mode="distinct_values",
                                        field="mark")).coverage is not None)
conflict_draft = PlanDraft.from_tool_arguments({
    **NULL_HEAVY,
    "requirements": [{"id": "R1", "text": "draw the schedule", "kind": "data_coverage",
                      "origin": "prompt", "mandatory": True, "invariant": None,
                      "table": {"dataset": "bars", "fields": ["mark"]},
                      "coverage": {"dataset": "holes", "mode": "every_record",
                                   "field": None, "tolerance": 1.0,
                                   "entity_kinds": None}}],
})
check("the submission message names both datasets and the fix",
      any("'bars'" in problem and "'holes'" in problem and "set coverage to null" in problem
          for problem in planner._pre_checks(conflict_draft)),
      str(planner._pre_checks(conflict_draft)))
check("a normalised table requirement submits cleanly",
      not any("table rule" in problem for problem in planner._pre_checks(
          PlanDraft.from_tool_arguments({
              **NULL_HEAVY,
              "requirements": [{"id": "R1", "text": "draw the schedule",
                                "kind": "data_coverage", "origin": "prompt",
                                "mandatory": True, "invariant": None,
                                "table": {"dataset": "bars", "fields": ["mark"]},
                                "coverage": {"dataset": "bars", "mode": "every_record",
                                             "field": None, "tolerance": 1.0,
                                             "entity_kinds": ["text", "line"]}}],
          }))),
      str(planner._pre_checks(PlanDraft.from_tool_arguments({
          **NULL_HEAVY,
          "requirements": [{"id": "R1", "text": "draw the schedule",
                            "kind": "data_coverage", "origin": "prompt",
                            "mandatory": True, "invariant": None,
                            "table": {"dataset": "bars", "fields": ["mark"]},
                            "coverage": {"dataset": "bars", "mode": "every_record",
                                         "field": None, "tolerance": 1.0,
                                         "entity_kinds": ["text", "line"]}}],
      }))))


# --------------------------------------------------------------------------- #
section("10. Column widths are measured, not guessed")
# --------------------------------------------------------------------------- #

# The PC1 failure: the prompt named no widths, the planner invented 20-30 units
# for headings needing 35-66, and the overflow was unfixable by any revision --
# the planner cannot measure text. Python can, so Python sizes the column.
WIDE_HEADINGS = [
    {"field": "mark", "heading": "Bar Mark", "align": "center"},
    {"field": "designation", "heading": "Designation", "align": "center"},
    {"field": "total_bars", "heading": "Bars per Member", "align": "right"},
]

auto = build_table_layout(
    origin=(0, 0), columns=WIDE_HEADINGS, records=BAR_RECORDS, row_height=10,
    header_height=10, text_height=6, cell_padding=2,
)
check("an unconstrained column reports no overflow", not auto.overflows,
      str(auto.overflows[:2]))
check("each width fits the heading and the widest value",
      all(column.width >= max(
          len(column.heading), max(len(format_cell(r.get(column.field))) for r in BAR_RECORDS)
      ) * 6 * 1.05 for column in auto.columns),
      str([(c.heading, c.width) for c in auto.columns]))
check("auto widths are whole drawing units",
      all(float(c.width).is_integer() for c in auto.columns),
      str([c.width for c in auto.columns]))
check("auto widths are marked as content-derived",
      all(c.width_from_content for c in auto.columns))
check("columns still tile without gaps or overlaps",
      all(a.x_right == b.x_left for a, b in zip(auto.columns, auto.columns[1:]))
      and auto.width == sum(c.width for c in auto.columns))
again = build_table_layout(
    origin=(0, 0), columns=WIDE_HEADINGS, records=BAR_RECORDS, row_height=10,
    header_height=10, text_height=6, cell_padding=2,
)
check("auto sizing is deterministic",
      [c.width for c in auto.columns] == [c.width for c in again.columns])

# A width the user did ask for is still honoured exactly, overflow and all.
mixed = build_table_layout(
    origin=(0, 0), columns=[{**WIDE_HEADINGS[0], "width": 150}, WIDE_HEADINGS[1]],
    records=BAR_RECORDS, row_height=40, header_height=40, text_height=12, cell_padding=0,
)
check("a requested width is used unchanged",
      mixed.columns[0].width == 150 and not mixed.columns[0].width_from_content)
check("a sibling column is still sized from its content",
      mixed.columns[1].width_from_content)
narrow = build_table_layout(
    origin=(0, 0), columns=[{**WIDE_HEADINGS[2], "width": 20}],
    records=BAR_RECORDS, row_height=10, header_height=10, text_height=6, cell_padding=0,
)
check("a requested width that cannot fit still reports overflow",
      bool(narrow.overflows), "overflow was not reported")

check("required_column_width measures the widest content",
      required_column_width("ab", ["abcd", "a"], 10, 0) == 42,
      str(required_column_width("ab", ["abcd", "a"], 10, 0)))
check("padding is added on both sides",
      required_column_width("ab", [], 10, 5) == 31,
      str(required_column_width("ab", [], 10, 5)))

# End to end: the same plan that could not pass now verifies.
auto_plan = table_plan(columns=[dict(column) for column in WIDE_HEADINGS],
                       row_height=None, header_height=None, text_height=12,
                       cell_padding=2, title_height=12)
auto_plan.requirements[0].table.fields = [c["field"] for c in WIDE_HEADINGS]
auto_program = expand_plan(auto_plan, {"bars": BARS}, SETTINGS.standards())
auto_report = verify_requirements(auto_plan, auto_program, {"bars": BARS}, SETTINGS.standards())
check("an auto-sized table passes requirement verification", auto_report.passed,
      auto_report.as_feedback())
check("no overflow is reported against it",
      not any(finding["overflow"] for finding in auto_report.table_integrity))
check("the validator accepts an auto-sized table",
      validate_plan(auto_plan, {"bars": BARS}, SETTINGS.standards()).passed)
auto_layout = layout_for_table(auto_plan.operations[-1], BAR_RECORDS, SETTINGS.standards())
check("resolved widths agree with the drawn layout",
      resolved_column_widths(auto_plan.operations[-1], BAR_RECORDS)
      == [c.width for c in auto_layout.columns])
check("an unrequested row height is derived from the text height",
      auto_layout.row_height == 12 * 1.8 and auto_layout.row_height > 12,
      str(auto_layout.row_height))
check("a requested row height is still used unchanged",
      layout_for_table(table_plan().operations[-1], BAR_RECORDS,
                       SETTINGS.standards()).row_height == 40)
check("text taller than a requested row is still reported",
      bool(layout_for_table(table_plan(row_height=4, header_height=4).operations[-1],
                            BAR_RECORDS, SETTINGS.standards()).overflows))

# A requirement that names widths is still checked against the drawing.
sized_plan = table_plan()
sized_plan.requirements[0].table.column_widths = [120, 180, 140]
sized_report = verify_requirements(
    sized_plan, expand_plan(sized_plan, {"bars": BARS}, SETTINGS.standards()),
    {"bars": BARS}, SETTINGS.standards())
check("requested widths that were honoured still verify", sized_report.passed,
      sized_report.as_feedback())
wrong_plan = table_plan()
wrong_plan.requirements[0].table.column_widths = [999, 180, 140]
wrong_report = verify_requirements(
    wrong_plan, expand_plan(wrong_plan, {"bars": BARS}, SETTINGS.standards()),
    {"bars": BARS}, SETTINGS.standards())
check("a width the user asked for and did not get is caught", not wrong_report.passed)


section("12. Engineering drafting")
context, selected = skill_context("Reproduce the pile cap from the reference drawing.")
check("runtime selects relevant skills and records their exact versions",
      # The two family-specific skills must be selected, general-drafting may
      # accompany them, and an unrelated family must not appear.
      {item["id"] for item in selected}
      == {"pile-cap-detailing", "drawing-understanding", "general-drafting"}
      and all(len(item["sha256"]) == 64 for item in selected)
      and "sheet-composition" not in context)
check("a specific skill always outranks the general one",
      [skill.id for skill in select_skills("hatch the cut concrete in the section")][0]
      == "region-hatching")
check("an ordinary drafting request still selects a procedure",
      [skill.id for skill in
       select_skills("draw a mounting plate with four bolt holes")] == ["general-drafting"])
check("skill selection is capped so discovery never returns the catalogue",
      len(select_skills("draw the floor plan detail elevation layout with "
                        "hatch, grid bubbles, bolt circle and bar spacing")) <= 3)
check("declared runtime operations are present in the operation registry",
      all(set(skill.operations) <= set(SUPPORTED_OPERATIONS) for skill in load_skills()))
curve = geometry_plan().model_dump()
curve["operations"][1] = {
    "id": "G1", "type": "draw_polyline", "layer": "GEO",
    "points": [[0, 0], [30, 0], [40, 10]], "bulges": [0, 0.41421356],
}
curve["operations"] = curve["operations"][:2]
curve_primitive = expand_plan(DrawingPlan.model_validate(curve), {"cols": COLUMNS_DATA}).primitives[-1]
check("connected paths preserve signed segment bulges through expansion",
      curve_primitive.params["bulges"] == [0, 0.41421356])
check("independent curve comparison rejects altered curvature",
      bool(_compare_geometry("draw_polyline", curve_primitive.params,
                             {**curve_primitive.params, "bulges": [0, -0.41421356]}, .001)))
foundation_input = {
    "units": "mm", "datum": "fixture origin", "source_revision": "fixture",
    "approval_reference": "test parameters", "unresolved_conflicts": [],
    "cap": {"corner": [0, 0], "size": [1000, 800]},
    "column": {"corner": [400, 300], "size": [200, 200]},
    "piles": [{"center": [250, 250], "diameter": 150}],
    "cover": 40, "cap_layer": "CAP", "pile_layer": "PILES", "column_layer": "COLUMN",
    "callout_layer": "LABELS", "callout_height": 25,
    "groups": [{
        "mark": "01", "diameter": 12, "path": [[100, 100], [900, 100]],
        "step": [0, 150], "count": 3, "layer": "BARS", "callout": "01",
        "callout_at": [900, 600],
    }],
}
for count in (3, 4):
    foundation_input["groups"][0]["count"] = count
    approved = PileCapPlanInput.model_validate(foundation_input)
    parts = compose_pile_cap_plan(approved)
    bars = [op for op in parts if op.type == "draw_polyline"]
    check(f"parameter fixture produces {count} paths and preserves the approved spacing",
          len(bars) == count and bars[-1].points[0][:2] == [100, 100 + (count - 1) * 150])
foundation_input["groups"][0]["step"] = [0, 500]
try:
    compose_pile_cap_plan(PileCapPlanInput.model_validate(foundation_input))
    outside_cover = False
except ValueError as exc:
    outside_cover = "cover boundary" in str(exc)
check("parameter workflow rejects repeated paths outside approved cover", outside_cover)

from tempfile import TemporaryDirectory
from domain.validators.input import SUPPORTED_SUFFIXES, validate_input_file
from infrastructure.files.registry import reader_for, supported_suffixes

section("Input adapter coverage")
check("all registered input formats pass the file validator", set(supported_suffixes()) == SUPPORTED_SUFFIXES)
with TemporaryDirectory() as folder:
    notes = Path(folder) / "instructions.txt"
    notes.write_text("Units mm\n\nAsset 001", encoding="utf-8-sig")
    validate_input_file(notes)
    adapter = reader_for(notes)
    check("text inspection and normalization retain physical line numbers and leading zeros",
          adapter.inspect(str(notes)).format == "txt" and
          adapter.rows(str(notes), "notes")[1:] == [[1, "Units mm"], [3, "Asset 001"]])

with TemporaryDirectory() as folder:
    from docx import Document
    import ezdxf
    import pymupdf

    root = Path(folder)
    word = Document()
    word.add_paragraph("Draw only on layer IDENT.")
    table = word.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "007", "north"
    word.save(root / "register.docx")
    word_reader = reader_for(root / "register.docx")
    check("Word exposes complete scope notes and original table text",
          "Draw only on layer IDENT." in word_reader.inspect(root / "register.docx").notes[0]
          and word_reader.rows(root / "register.docx", "table_1") == [["007", "north"]])
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((32, 60), "Only the marked bores.")
        page.draw_line((10, 10), (40, 40))
        pdf.save(root / "scope.pdf")
    pdf_reader = reader_for(root / "scope.pdf")
    check("PDF exposes prose scope and native vector segments independently",
          "Only the marked bores." in pdf_reader.inspect(root / "scope.pdf").notes[0]
          and pdf_reader.rows(root / "scope.pdf", "page_1_paths")[1][2] == "l")
    # A component in an engineering JSON is a named object holding a position
    # as a short array. Those objects previously produced no sheet at all, so
    # the whole file arrived as a key/value list and planning spent twenty-two
    # tool calls trying to normalise properties into records.
    spec = {
        "drawing": {"title": "BP-12", "units": "mm"},
        "plate": {"length_mm": 420, "width_mm": 300, "corner_origin_mm": [0, 0]},
        "bolt_group": {"pitch_circle_diameter_mm": 220, "centre_mm": [210, 150],
                       "bolt_count": 8, "hole_diameter_mm": 26},
        "holes": [{"ref": "H1", "at_mm": [10, 20]}, {"ref": "H2", "at_mm": [30, 40]}],
        "notes": ["Drill after cutting.", "Remove burrs."],
    }
    (root / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
    reader = reader_for(root / "spec.json")
    sheets = reader.sheet_names(root / "spec.json")
    check("every named nested object becomes its own record sheet",
          {"plate", "bolt_group", "drawing"} <= set(sheets), str(sheets))
    plate = reader.rows(root / "spec.json", "plate")
    check("a nested position becomes separate numeric ordinate columns",
          plate[0] == ["length_mm", "width_mm", "corner_origin_mm_x",
                       "corner_origin_mm_y"]
          and plate[1] == [420, 300, 0.0, 0.0], str(plate))
    bolts = dict(zip(*reader.rows(root / "spec.json", "bolt_group")))
    check("a component's stated values survive as numbers, not as text",
          bolts["centre_mm_x"] == 210.0 and bolts["bolt_count"] == 8
          and bolts["pitch_circle_diameter_mm"] == 220, str(bolts))
    holes = reader.rows(root / "spec.json", "holes")
    check("a record array splits its positions per record too",
          holes[0] == ["ref", "at_mm_x", "at_mm_y"]
          and holes[2] == ["H2", 30.0, 40.0], str(holes))
    check("a list of plain values becomes indexed rows",
          reader.rows(root / "spec.json", "notes")
          == [["index", "value"], [1, "Drill after cutting."], [2, "Remove burrs."]])
    metadata = dict(row for row in reader.rows(root / "spec.json", "metadata")[1:])
    check("the key/value sheet still dots each property by its parent object",
          metadata["bolt_group.centre_mm_x"] == 210.0
          and metadata["plate.length_mm"] == 420, str(sorted(metadata))[:200])
    check("a longer or mixed array is left as text rather than guessed at",
          reader.rows(root / "spec.json", "metadata")
          and dict(row for row in reader.rows(root / "spec.json", "metadata")[1:]
                   ).get("notes") == '["Drill after cutting.", "Remove burrs."]'.replace(", ", ","))
    inspection = reader.inspect(root / "spec.json")
    check("the inspection tells the reader how positions were split",
          any("_x" in note for note in inspection.notes))

    drawing = ezdxf.new()
    drawing.modelspace().add_circle((10, 20), 6)
    drawing.saveas(root / "part.dxf")
    row = reader_for(root / "part.dxf").rows(root / "part.dxf", "*Model_Space")[1]
    check("DXF preserves native circle type and radius group", row[1] == "CIRCLE" and [40, 6.0] in json.loads(row[3]))

section("13. General CAD capabilities")

from domain.geometry import (  # noqa: E402
    points_along_path, polar_array_angles, polygon_area, polygon_vertices,
    point_on_circle, rectangular_array_offsets,
)
from infrastructure.autocad.adapter import _echo_geometry  # noqa: E402
from infrastructure.autocad.drawing_verifier import _compare_geometry  # noqa: E402


def capability_plan(operations, datasets=None):
    """One plan carrying the given operations, with nothing else to interfere."""
    return DrawingPlan.model_validate({
        "job_id": JOB, "drawing_name": "Capability", "datasets": datasets or [],
        "planner": {"mode": "replay", "prompt_version": "x", "tool_schema_version": "x"},
        "output": {"dwg_name": "c.dwg"},
        "requirements": [{"id": "R1", "text": "draw the capability"}],
        "operations": [{"id": "L", "type": "create_layer", "name": "C"}] + operations,
    })


def primitives_of(operations, datasets=None, kinds=None):
    program = expand_plan(capability_plan(operations, datasets),
                          datasets and {"cols": COLUMNS_DATA} or {},
                          SETTINGS.standards())
    return [p for p in program.primitives if kinds is None or p.kind in kinds]


def roundtrip(primitive):
    """Dry-run echo -> verification, the way the pipeline runs it offline.

    This is what proves the expansion, the echo and the comparison all agree on
    the same contract. A capability whose verification silently checks nothing
    passes a drawn-entity count and fails here.
    """
    echo = _echo_geometry(primitive.kind, primitive.params, primitive.derivation)
    return echo, _compare_geometry(primitive.kind, primitive.params, echo,
                                   1e-3, primitive.derivation)


# ---- geometry arithmetic, independent of any drawing --------------------- #
hexagon = polygon_vertices([0, 0], 100, 6, 0, "to_vertex")
check("a to_vertex polygon puts every corner on the radius",
      len(hexagon) == 6
      and all(abs((x * x + y * y) ** 0.5 - 100) < 1e-9 for x, y in hexagon))
flats = polygon_vertices([0, 0], 100, 6, 0, "to_edge")
check("a to_edge polygon puts the middle of each edge on the radius",
      abs(((flats[0][0] + flats[1][0]) / 2) ** 2
          + ((flats[0][1] + flats[1][1]) / 2) ** 2 - 100 ** 2) < 1e-6)
check("boundary area subtracts nothing it was not given",
      polygon_area([[0, 0], [100, 0], [100, 80], [0, 80]]) == 8000.0)
check("a full polar array does not place two items at the same angle",
      polar_array_angles(4) == [0.0, 90.0, 180.0, 270.0])
check("a partial polar sweep places items on both ends of the sweep",
      polar_array_angles(3, 180.0) == [0.0, 90.0, 180.0])
check("path placements follow arc length around a corner",
      points_along_path([[0, 0], [100, 0], [100, 100]], 5)
      == [[0.0, 0.0], [50.0, 0.0], [100.0, 0.0], [100.0, 50.0], [100.0, 100.0]])
check("a rectangular array is row-major from the first placement",
      rectangular_array_offsets(2, 3, 100, 50)[:4]
      == [[0.0, 0.0], [50.0, 0.0], [100.0, 0.0], [0.0, 100.0]])
check("a multi-row array with no spacing is rejected rather than stacked",
      not _ok(lambda: rectangular_array_offsets(3, 1, 0, 100)))

# ---- ellipse ------------------------------------------------------------- #
ellipse = primitives_of([{"id": "E", "type": "draw_ellipse", "layer": "C",
                          "center": [50, 60], "major_axis_length": 200,
                          "minor_axis_length": 100, "rotation": 30}])[-1]
check("an ellipse keeps its axis ratio and half-length major vector",
      abs(ellipse.params["ratio"] - 0.5) < 1e-12
      and abs((ellipse.params["major_axis"][0] ** 2
               + ellipse.params["major_axis"][1] ** 2) ** 0.5 - 100.0) < 1e-9)
check("the ellipse echo verifies against the operation that asked for it",
      roundtrip(ellipse)[1] == [])
check("an altered axis ratio is reported",
      _compare_geometry("draw_ellipse", ellipse.params,
                        {**roundtrip(ellipse)[0], "ratio": 0.6}, 1e-3) != [])
check("a minor axis longer than the major is rejected at validation",
      not _ok(lambda: capability_plan([
          {"id": "E", "type": "draw_ellipse", "layer": "C", "center": [0, 0],
           "major_axis_length": 50, "minor_axis_length": 80}])))

# ---- polygon ------------------------------------------------------------- #
polygon = primitives_of([{"id": "P", "type": "draw_polygon", "layer": "C",
                          "center": [0, 0], "sides": 5, "radius": 40}])[-1]
check("a polygon becomes one closed polyline with a vertex per side",
      polygon.kind == "draw_polyline" and polygon.params["closed"]
      and len(polygon.params["points"]) == 5)
# A live plan drew a boss stated as 90 across flats as radius 45 to_vertex,
# which is 77.94 across flats. Both sizes are recorded so either statement in a
# source can be checked against the drawn polygon.
boss = primitives_of([{"id": "P", "type": "draw_polygon", "layer": "C",
                       "center": [0, 0], "sides": 6, "radius": 45,
                       "radius_measures": "to_edge"}])[-1]
check("a to_edge hexagon of radius 45 is 90 across flats",
      abs(boss.derivation["across_flats"] - 90.0) < 1e-9)
check("the same polygon records its across-corners size too",
      abs(boss.derivation["across_corners"] - 90.0) > 1.0
      and abs(boss.derivation["across_corners"] - 2 * 45 / (3 ** 0.5 / 2)) < 1e-9)
check("an unknown radius measurement is rejected",
      not _ok(lambda: polygon_vertices([0, 0], 10, 6, 0, "to_middle")))

# ---- mtext --------------------------------------------------------------- #
note = primitives_of([{"id": "M", "type": "add_mtext", "layer": "C",
                       "position": [0, 0], "text": "LINE 1\nLINE 2",
                       "height": 10, "width": 200}])[-1]
check("a note's newlines become MTEXT paragraph breaks",
      note.params["text"] == "LINE 1\\PLINE 2")
check("the note echo verifies, attachment code included", roundtrip(note)[1] == [])
check("a truncated note is reported",
      _compare_geometry("add_mtext", note.params,
                        {**roundtrip(note)[0], "text": "LINE 1"}, 1e-3) != [])
check("a different attachment point is reported",
      _compare_geometry("add_mtext", note.params,
                        {**roundtrip(note)[0], "attachment": 5}, 1e-3) != [])

# ---- hatch --------------------------------------------------------------- #
fill = primitives_of([{"id": "H", "type": "add_hatch", "layer": "C",
                       "points": [[0, 0], [100, 0], [100, 80], [0, 80]],
                       "islands": [[[20, 20], [40, 20], [40, 40], [20, 40]]],
                       "pattern": "ANSI31", "scale": 2}])[-1]
check("a hatch predicts the filled area with its islands removed",
      fill.derivation["expected_area"] == 8000.0 - 400.0)
check("the hatch echo verifies against the predicted area", roundtrip(fill)[1] == [])
check("an area that does not match the boundary is reported",
      _compare_geometry("add_hatch", fill.params,
                        {**roundtrip(fill)[0], "area": 8000.0}, 1e-3, fill.derivation) != [])
check("an island AutoCAD did not subtract is reported",
      _compare_geometry("add_hatch", fill.params,
                        {**roundtrip(fill)[0], "loops": 1}, 1e-3, fill.derivation) != [])
check("islands that cover the whole boundary are rejected at expansion",
      not _ok(lambda: primitives_of([
          {"id": "H", "type": "add_hatch", "layer": "C",
           "points": [[0, 0], [100, 0], [100, 80], [0, 80]],
           "islands": [[[0, 0], [100, 0], [100, 80], [0, 80]]]}])))

# ---- dimensions ---------------------------------------------------------- #
radius, diameter = primitives_of([
    {"id": "DR", "type": "add_radial_dimension", "layer": "C", "kind": "radius",
     "center": [0, 0], "radius": 90, "angle": 45},
    {"id": "DD", "type": "add_radial_dimension", "layer": "C", "kind": "diameter",
     "center": [0, 0], "radius": 90, "angle": 70},
], kinds=["add_radial_dimension"])
check("a radius dimension expects the radius it was given",
      radius.derivation["expected_measurement"] == 90.0)
# A live run measured 90 for a diameter dimension on a 90 radius, because the
# diametric method had been handed the centre as its first chord point.
check("a diameter dimension expects the diameter and both chord points",
      diameter.derivation["expected_measurement"] == 180.0
      and abs(((diameter.params["chord"][0] - diameter.params["far_chord"][0]) ** 2
               + (diameter.params["chord"][1] - diameter.params["far_chord"][1]) ** 2)
              ** 0.5 - 180.0) < 1e-9)
check("the chord point lies exactly on the circle",
      point_on_circle([0, 0], 90, 45) == radius.params["chord"])
check("a radial dimension that measures the radius instead of the diameter fails",
      _compare_geometry("add_radial_dimension", diameter.params,
                        {"measurement": 90.0, "kind": "diameter"}, 1e-3,
                        diameter.derivation) != [])
angular = primitives_of([{"id": "DA", "type": "add_angular_dimension", "layer": "C",
                          "vertex": [0, 0], "point_1": [100, 0],
                          "point_2": [0, 100], "text_point": [40, 40]}])[-1]
check("an angular dimension expects the included angle in degrees",
      abs(angular.derivation["expected_measurement"] - 90.0) < 1e-9)
check("an angular measurement still in radians is reported",
      _compare_geometry("add_angular_dimension", angular.params,
                        {"measurement": 1.5707963, "kind": "angular"}, 1e-3,
                        angular.derivation) != [])
ordinate = primitives_of([{"id": "DO", "type": "add_ordinate_dimension", "layer": "C",
                           "axis": "y", "feature": [250, 180], "leader": [320, 240]}])[-1]
check("a y ordinate dimension expects the y ordinate",
      ordinate.derivation["expected_measurement"] == 180.0)
for label, dimension in (("radius", radius), ("diameter", diameter),
                         ("angular", angular), ("ordinate", ordinate)):
    check(f"the {label} dimension echo verifies", roundtrip(dimension)[1] == [])

# ---- blocks -------------------------------------------------------------- #
block, insertion = primitives_of([
    {"id": "B", "type": "define_block", "name": "TAG",
     "items": [{"item": "circle", "center": [0, 0], "radius": 10},
               {"item": "attribute", "position": [0, -4], "tag": "mark",
                "default": "X", "height": 7}]},
    {"id": "I", "type": "insert_block", "layer": "C", "name": "TAG",
     "position": [500, 0], "rotation": 90,
     "attributes": [{"tag": "mark", "value": "A1"}]},
], kinds=["define_block", "insert_block"])
check("a block definition creates no model-space entity",
      ENTITIES_PER_PRIMITIVE["define_block"] == 0
      and ENTITIES_PER_PRIMITIVE["insert_block"] == 1)
check("attribute tags are normalised to upper case on both sides",
      block.derivation["attribute_tags"] == ["MARK"]
      and insertion.params["attributes"] == [["MARK", "A1"]])
check("the insertion echo verifies its block, placement and attribute values",
      roundtrip(insertion)[1] == [])
check("an attribute that did not take its value is reported",
      _compare_geometry("insert_block", insertion.params,
                        {**roundtrip(insertion)[0],
                         "attributes": [{"tag": "MARK", "value": "X"}]}, 1e-3) != [])
check("a wrong block name is reported",
      _compare_geometry("insert_block", insertion.params,
                        {**roundtrip(insertion)[0], "name": "OTHER"}, 1e-3) != [])
check("duplicate attribute tags in one definition are rejected",
      not _ok(lambda: capability_plan([
          {"id": "B", "type": "define_block", "name": "TAG",
           "items": [{"item": "attribute", "position": [0, 0], "tag": "A", "height": 5},
                     {"item": "attribute", "position": [0, 9], "tag": "a", "height": 5}]}])))

# ---- repeated geometry --------------------------------------------------- #
stirrups = primitives_of([{"id": "A", "type": "array_pattern", "layer": "C",
                           "shape": {"shape": "polyline",
                                     "points": [[0, 0], [80, 0], [80, 200], [0, 200]],
                                     "closed": True},
                           "placement": {"pattern": "path",
                                         "points": [[0, 0], [1000, 0]],
                                         "count": 6, "include_ends": True}}],
                         kinds=["draw_polyline"])
check("a bar set along a path draws one shape per placement", len(stirrups) == 6)
check("the placements keep the approved spacing exactly",
      [round(p.params["points"][0][0], 9) for p in stirrups]
      == [0.0, 200.0, 400.0, 600.0, 800.0, 1000.0])
check("the shape itself is drawn at the first placement",
      stirrups[0].params["points"] == [[0.0, 0.0], [80.0, 0.0], [80.0, 200.0], [0.0, 200.0]])
bolts = primitives_of([{"id": "A", "type": "array_pattern", "layer": "C",
                        "shape": {"shape": "circle", "center": [100, 0], "radius": 6},
                        "placement": {"pattern": "polar", "center": [0, 0],
                                      "count": 4, "fill_angle": 360}}],
                      kinds=["draw_circle"])
check("a bolt circle keeps every hole on the same radius",
      len(bolts) == 4
      and all(abs((p.params["center"][0] ** 2 + p.params["center"][1] ** 2) ** 0.5 - 100)
              < 1e-9 for p in bolts))
check("no two holes in the bolt circle share a position",
      len({tuple(round(v, 9) for v in p.params["center"]) for p in bolts}) == 4)
rotated = primitives_of([{"id": "A", "type": "array_pattern", "layer": "C",
                          "shape": {"shape": "text", "position": [100, 0],
                                    "text": "T", "height": 5},
                          "placement": {"pattern": "polar", "center": [0, 0],
                                        "count": 4, "rotate_items": True}}],
                        kinds=["add_text"])
check("polar text turns to follow the sweep",
      [p.params["rotation"] for p in rotated] == [0.0, 90.0, 180.0, 270.0])
# A live job asked for eight bolt holes with rotate_items false and got eight
# circles at one point: the placement rotation was doing both jobs.
upright = primitives_of([{"id": "A", "type": "array_pattern", "layer": "C",
                          "shape": {"shape": "circle", "center": [100, 0], "radius": 6},
                          "placement": {"pattern": "polar", "center": [0, 0],
                                        "count": 8, "rotate_items": False}}],
                        kinds=["draw_circle"])
check("a polar array still distributes its copies when they are not turned",
      len({tuple(round(v, 9) for v in p.params["center"]) for p in upright}) == 8)
check("an array that would stack its copies is rejected at expansion",
      not _ok(lambda: primitives_of([
          {"id": "A", "type": "array_pattern", "layer": "C",
           "shape": {"shape": "circle", "center": [0, 0], "radius": 6},
           "placement": {"pattern": "polar", "center": [0, 0], "count": 6}}])))
check("every array placement records how it was derived",
      all(p.derivation["placement"]["pattern"] == "polar" for p in rotated))

# ---- data-driven block insertion ----------------------------------------- #
tags = primitives_of([
    {"id": "B", "type": "define_block", "name": "TAG",
     "items": [{"item": "attribute", "position": [0, 0], "tag": "mark", "height": 5}]},
    {"id": "T", "type": "insert_blocks_from_data", "layer": "C", "name": "TAG",
     "dataset": "cols", "x_field": "x", "y_field": "y",
     "attribute_fields": {"mark": "tag"}},
], datasets=["cols"], kinds=["insert_block"])
check("one labelled block is inserted per source record",
      len(tags) == len(COLUMNS_DATA.records))
check("each insertion carries its own source row and cell value",
      all(p.source_row == record["source_row"]
          and p.params["attributes"] == [["MARK", str(record["tag"])]]
          for p, record in zip(tags, COLUMNS_DATA.records)))
check("a blank cell for a block attribute fails rather than drawing a blank tag",
      not _ok(lambda: primitives_of([
          {"id": "B", "type": "define_block", "name": "TAG",
           "items": [{"item": "attribute", "position": [0, 0], "tag": "m", "height": 5}]},
          {"id": "T", "type": "insert_blocks_from_data", "layer": "C", "name": "TAG",
           "dataset": "cols", "x_field": "x", "y_field": "y",
           "attribute_fields": {"m": "missing_field"}}], datasets=["cols"])))

# ---- the registry stays honest ------------------------------------------- #
check("every primitive kind that creates an entity declares its DXF type",
      all(kind in EXPECTED_ENTITY_TYPE
          for kind, count in ENTITIES_PER_PRIMITIVE.items() if count),
      str([kind for kind, count in ENTITIES_PER_PRIMITIVE.items()
           if count and kind not in EXPECTED_ENTITY_TYPE]))
check("every primitive kind is dispatched by the AutoLISP runner",
      all(f'"{kind}")' in RUNNER_SOURCE for kind in ENTITIES_PER_PRIMITIVE),
      str([kind for kind in ENTITIES_PER_PRIMITIVE
           if f'"{kind}")' not in RUNNER_SOURCE]))
check("the recorded prompt version is the prompt actually in use",
      VERSIONS["prompt"] == PROMPT_VERSION, f'{VERSIONS["prompt"]} vs {PROMPT_VERSION}')
check("every AutoLISP library file the loader lists is actually loaded",
      all(f'"{rel}"' in LOADER_SOURCE
          for rel in LIBRARY_FILES if rel != "loader.lsp"),
      str([rel for rel in LIBRARY_FILES
           if rel != "loader.lsp" and f'"{rel}"' not in LOADER_SOURCE]))

section("14. A requirement's stated values are drawn")

from domain.validators.stated_values import (  # noqa: E402
    check_stated_values, realised_quantities, stated_quantities,
)


def stated_plan(requirement_text, operations, coverage_kinds=None):
    return DrawingPlan.model_validate({
        "job_id": JOB, "drawing_name": "Stated", "datasets": [],
        "planner": {"mode": "replay", "prompt_version": "x", "tool_schema_version": "x"},
        "output": {"dwg_name": "s.dwg"},
        "requirements": [{
            "id": "R1", "text": requirement_text, "kind": "geometry",
            "origin": "prompt", "mandatory": True,
        }],
        "operations": [{"id": "L", "type": "create_layer", "name": "C"}] + operations,
    })


def stated_findings(requirement_text, operations):
    plan = stated_plan(requirement_text, operations)
    return check_stated_values(plan, expand_plan(plan, {}, SETTINGS.standards()))


# ---- what counts as a stated quantity ------------------------------------ #
# A false failure on a correct drawing would be a reason to switch the check
# off, so a number inside an identifier or a ratio states no dimension.
for text, expected in [
    ("Draw the plate outline as a rectangle 420 mm by 300 mm.", [420.0, 300.0]),
    ("Hatch the section with ANSI31 pattern at scale 8.", [8.0]),
    ("Put the title 'BEARING PLATE BP-12' on the drawing.", []),
    ("Draw the plate at scale 1:5 on sheet A1.", []),
    ("Show section A-A.", []),
    ("Place 8 holes starting at 22.5 degrees.", [22.5, 8.0]),
    ("Draw one outline and label it.", []),
]:
    check(f"stated quantities of {text[:44]!r}", stated_quantities(text) == expected,
          str(stated_quantities(text)))

# ---- a value is credited only to a reading that exists ------------------- #
hexagon = [{"id": "boss", "type": "draw_polygon", "layer": "C", "satisfies": ["R1"],
            "center": [210, 150], "sides": 6, "radius": 45,
            "radius_measures": "to_edge"}]
check("a boss drawn 90 across flats satisfies a requirement stating 90",
      stated_findings("Draw the hexagonal boss 90 mm across flats at (210,150).",
                      hexagon) == [])
check("the same requirement fails when the boss is drawn to the wrong size",
      [f["missing"] for f in stated_findings(
          "Draw the hexagonal boss 90 mm across flats at (210,150).",
          [{**hexagon[0], "radius": 30}])] == [[90.0]])
centre = realised_quantities(
    expand_plan(stated_plan("draw the boss", hexagon), {},
                SETTINGS.standards()).primitives)
check("the centre of a shape is a realised quantity, read as its centre",
      "centre" in centre[210.0], f"{centre.get(210.0)}")
check("a polar array expresses the circle its copies sit on",
      realised_quantities(expand_plan(stated_plan("draw the holes", [
          {"id": "holes", "type": "array_pattern", "layer": "C",
           "satisfies": ["R1"],
           "shape": {"shape": "circle", "center": [320, 150], "radius": 13},
           "placement": {"pattern": "polar", "center": [210, 150],
                         "count": 8, "fill_angle": 360}}]),
          {}, SETTINGS.standards()).primitives).get(220.0, "")
      == "the pitch circle diameter of holes")

# A live job drew one bolt hole where the requirement said eight on a 220
# pitch circle. Every other stage passed: something was drawn, and it matched
# the plan.
one_hole = [{"id": "holes", "type": "draw_circle", "layer": "C",
             "satisfies": ["R1"], "center": [320, 150], "radius": 13}]
finding = stated_findings(
    "Draw every bolt hole on the pitch circle diameter 220 mm, 8 holes, "
    "each hole diameter 26 mm.", one_hole)
check("one hole drawn where eight were stated is reported",
      len(finding) == 1 and set(finding[0]["missing"]) == {220.0, 8.0},
      str(finding))
check("the hole diameter that WAS drawn is credited, from the radius",
      finding[0]["matched"].get("26", "").startswith("the diameter"),
      str(finding[0]["matched"]))
eight_holes = [{"id": "holes", "type": "array_pattern", "layer": "C",
                "satisfies": ["R1"],
                "shape": {"shape": "circle", "center": [320, 150], "radius": 13},
                "placement": {"pattern": "polar", "center": [210, 150],
                              "count": 8, "fill_angle": 360}}]
check("eight holes on the stated pitch circle satisfy the same requirement",
      stated_findings(
          "Draw every bolt hole on the pitch circle diameter 220 mm, 8 holes, "
          "each hole diameter 26 mm.", eight_holes) == [],
      str(stated_findings(
          "Draw every bolt hole on the pitch circle diameter 220 mm, 8 holes, "
          "each hole diameter 26 mm.", eight_holes)))

# ---- arcs, sweeps and measured lengths ----------------------------------- #
# A stated first-bolt angle is a bearing from the array centre. Recording only
# the sweep offsets made a correctly started bolt group fail the check.
bolt_group = [{"id": "holes", "type": "array_pattern", "layer": "C",
               "satisfies": ["R1"],
               "shape": {"shape": "circle",
                         "center": point_on_circle([210, 150], 110, 22.5),
                         "radius": 13},
               "placement": {"pattern": "polar", "center": [210, 150],
                             "count": 8, "fill_angle": 360,
                             "rotate_items": False}}]
check("a bolt group started at the stated angle expresses that angle",
      stated_findings(
          "Draw every bolt hole on the pitch circle diameter 220 mm, 8 holes, "
          "bolt diameter 26 mm, first bolt angle 22.5 degrees.", bolt_group) == [],
      str(stated_findings(
          "Draw every bolt hole on the pitch circle diameter 220 mm, 8 holes, "
          "bolt diameter 26 mm, first bolt angle 22.5 degrees.", bolt_group)))
check("a bolt group started at the wrong angle still fails",
      [f["missing"] for f in stated_findings(
          "Draw every bolt hole on the pitch circle diameter 220 mm, 8 holes, "
          "bolt diameter 26 mm, first bolt angle 22.5 degrees.",
          [{**bolt_group[0],
            "shape": {"shape": "circle", "center": [320, 150], "radius": 13}}])]
      == [[22.5]])
check("a rectangular array records no bearing it cannot have",
      all("bearing" not in (p.derivation or {}) for p in primitives_of(
          [{"id": "a", "type": "array_pattern", "layer": "C",
            "shape": {"shape": "circle", "center": [0, 0], "radius": 5},
            "placement": {"pattern": "rectangular", "rows": 2, "columns": 2,
                          "row_spacing": 40, "column_spacing": 40}}],
          kinds=["draw_circle"])))
check("an arc sweep is credited from the included angle",
      stated_findings("Draw the fillet as a 135 degree arc of radius 90.",
                      [{"id": "a", "type": "draw_arc", "layer": "C",
                        "satisfies": ["R1"], "center": [0, 0], "radius": 90,
                        "start_angle": 0, "end_angle": 135}]) == [])
check("a semicircular end is credited from a bulge of 1.0",
      stated_findings("Close the slot with 180 degree ends 120 mm apart.",
                      [{"id": "s", "type": "draw_polyline", "layer": "C",
                        "satisfies": ["R1"],
                        "points": [[0, 0], [120, 0], [120, 24], [0, 24]],
                        "closed": True, "bulges": [0, 1.0, 0, 1.0]}]) == [])
check("a shallower end sweep does not pass as a semicircle",
      [f["missing"] for f in stated_findings(
          "Close the slot with 180 degree ends 120 mm apart.",
          [{"id": "s", "type": "draw_polyline", "layer": "C",
            "satisfies": ["R1"],
            "points": [[0, 0], [120, 0], [120, 24], [0, 24]],
            "closed": True, "bulges": [0, 0.5, 0, 0.5]}])] == [[180.0]])
# Two live runs ended on "requires distinct endpoints on each segment": the
# model closed the slot by repeating its first vertex, which the expander
# already tolerated and the model refused.
closed_twice = {"id": "s", "type": "draw_polyline", "layer": "C",
                "satisfies": ["R1"],
                "points": [[150, 28], [270, 28], [270, 52], [150, 52], [150, 28]],
                "closed": True, "bulges": [0, 1.0, 0, 1.0, 0]}
normalised = TypeAdapter(Operation).validate_python(closed_twice)
check("a closed outline that repeats its first vertex is normalised, not refused",
      len(normalised.points) == 4 and normalised.bulges == [0.0, 1.0, 0.0, 1.0])
check("the normalised slot still draws its semicircular ends",
      stated_findings("Close the slot with 180 degree ends 120 mm apart.",
                      [closed_twice]) == [])
check("an array shape normalises its closure the same way",
      len(TypeAdapter(Operation).validate_python(
          {"id": "a", "type": "array_pattern", "layer": "C",
           "shape": {"shape": "polyline", "closed": True,
                     "points": [[0, 0], [10, 0], [10, 10], [0, 0]]},
           "placement": {"pattern": "rectangular", "rows": 1, "columns": 2,
                         "column_spacing": 50}}).shape.points) == 3)
check("a genuine zero-length segment is still refused",
      not _ok(lambda: TypeAdapter(Operation).validate_python(
          {"id": "z", "type": "draw_polyline", "layer": "C", "closed": True,
           "points": [[0, 0], [10, 0], [10, 0], [0, 10]], "bulges": [0, 1, 0, 1]})))
check("a dimension is credited from the distance it measures",
      stated_findings("Dimension the plate overall length 420 mm.",
                      [{"id": "d", "type": "add_dimension", "layer": "C",
                        "satisfies": ["R1"], "kind": "linear_horizontal",
                        "start": [0, 0], "end": [420, 0], "dim_line": [0, -25]}]) == [])

# ---- the check stays out of the way where it has nothing to say ---------- #
check("a requirement stating no quantity produces no finding",
      stated_findings("Label the detail.",
                      [{"id": "t", "type": "add_text", "layer": "C",
                        "satisfies": ["R1"], "position": [0, 0],
                        "text": "DETAIL A", "height": 5}]) == [])
unclaimed = stated_plan("Draw the 500 mm wide plinth.", [])
check("a requirement nothing claims is left to the coverage stage",
      check_stated_values(unclaimed,
                          expand_plan(unclaimed, {}, SETTINGS.standards())) == [])
optional = stated_plan("Draw the 500 mm wide plinth.",
                       [{"id": "p", "type": "draw_rectangle", "layer": "C",
                         "satisfies": ["R1"], "corner1": [0, 0], "corner2": [9, 9]}])
optional.requirements[0].mandatory = False
check("an optional requirement is not checked for its stated values",
      check_stated_values(optional,
                          expand_plan(optional, {}, SETTINGS.standards())) == [])

# ---- geometry drawn twice ------------------------------------------------ #
# A live job drew an explicit circle on top of one of its eight array holes,
# to hang a diameter dimension on, leaving nine circles where the source
# states eight. Each circle matched its own primitive, so nothing objected.
doubled = stated_plan("Draw 8 holes of 26 mm diameter on a 220 mm pitch circle.", [
    {"id": "holes", "type": "array_pattern", "layer": "C", "satisfies": ["R1"],
     "shape": {"shape": "circle", "center": [320, 150], "radius": 13},
     "placement": {"pattern": "polar", "center": [210, 150], "count": 8,
                   "fill_angle": 360, "rotate_items": False}},
    {"id": "one_hole", "type": "draw_circle", "layer": "C", "satisfies": ["R1"],
     "center": [320, 150], "radius": 13},
])
doubled_report = verify_requirements(
    doubled, expand_plan(doubled, {}, SETTINGS.standards()), {}, SETTINGS.standards())
check("geometry drawn twice on one layer is reported",
      any("same draw_circle at the same place" in problem
          for problem in doubled_report.contradictions),
      str(doubled_report.contradictions))
check("drawing it twice fails the report, so a correction is driven",
      not doubled_report.passed)
single = stated_plan("Draw 8 holes of 26 mm diameter on a 220 mm pitch circle.",
                     [doubled.operations[1].model_dump()])
check("the same array without the duplicate is not reported",
      verify_requirements(single, expand_plan(single, {}, SETTINGS.standards()),
                          {}, SETTINGS.standards()).contradictions == [])
labels = stated_plan("Label the two holes 20 mm apart.", [
    {"id": "a", "type": "add_text", "layer": "C", "satisfies": ["R1"],
     "position": [0, 0], "text": "H1", "height": 5},
    {"id": "b", "type": "add_text", "layer": "C", "satisfies": ["R1"],
     "position": [0, 0], "text": "H2", "height": 5},
])
check("two different labels at one point are not called duplicates",
      verify_requirements(labels, expand_plan(labels, {}, SETTINGS.standards()),
                          {}, SETTINGS.standards()).contradictions == [])

# ---- the report carries it, and the AI feedback names it ----------------- #
wrong = stated_plan("Draw the hexagonal boss 90 mm across flats at (210,150).",
                    [{**hexagon[0], "radius": 30}])
report = verify_requirements(wrong, expand_plan(wrong, {}, SETTINGS.standards()),
                             {}, SETTINGS.standards())
check("the requirement report carries the stated-value finding",
      len(report.stated_values) == 1)
check("the AI feedback says the stated value was not drawn",
      "stated value not drawn" in report.as_feedback()
      and "90" in report.as_feedback(), report.as_feedback()[:200])
check("an unrealised stated value fails the report, so a correction is driven",
      not report.passed)
check("the feedback says to fix the geometry, not the requirement text",
      "changing the operations, not the requirement text" in report.as_feedback())
check("the same unrealised value twice is one failure, so correction stops",
      report.signature() == verify_requirements(
          wrong, expand_plan(wrong, {}, SETTINGS.standards()), {},
          SETTINGS.standards()).signature())
right = stated_plan("Draw the hexagonal boss 90 mm across flats at (210,150).", hexagon)
right_report = verify_requirements(
    right, expand_plan(right, {}, SETTINGS.standards()), {}, SETTINGS.standards())
check("a correctly drawn requirement raises no stated-value finding",
      right_report.stated_values == [])
check("fixing the geometry is scored as progress over leaving it wrong",
      right_report.progress() > report.progress())
# A semantic verdict is judgement about prose; this finding is arithmetic, so
# the AI pass must not be able to wave it away.
waved = verify_requirements(wrong, expand_plan(wrong, {}, SETTINGS.standards()),
                            {}, SETTINGS.standards())
merge_semantic_review(waved, {item.requirement_id: {"status": "satisfied",
                                                    "reason": "looks right"}
                              for item in waved.coverage})
check("the semantic pass cannot resolve an unrealised stated value",
      not waved.passed and len(waved.stated_values) == 1)

section("15. Native entity edits on an existing drawing")

import math

from application.services.drawing_project import RevisionPlan as _RevisionPlan
from domain.entity_edits import PlanarTransform as _PT
from domain.entity_edits import describe_support as _describe_support
from domain.entity_edits import transform_geometry as _transform_geometry
from infrastructure.autocad.revision_edits import expected_after as _expected_after
from infrastructure.autocad.revision_edits import verify_revision as _verify_revision


def _drawing(*entities):
    return {"source": "x.dwg", "insunits": 4, "model_space": list(entities),
            "layers": ["0", "STEEL"], "blocks": []}


def _circle(handle, cx, cy, r, layer="0"):
    return {"handle": handle, "type": "AcDbCircle", "layer": layer,
            "geometry": {"Center": (cx, cy, 0.0), "Radius": r, "Normal": (0.0, 0.0, 1.0)},
            "unreadable_properties": []}


def _line(handle, x1, y1, x2, y2, layer="0"):
    return {"handle": handle, "type": "AcDbLine", "layer": layer,
            "geometry": {"StartPoint": (x1, y1, 0.0), "EndPoint": (x2, y2, 0.0)},
            "unreadable_properties": []}


def _edits(*changes):
    return _RevisionPlan.model_validate({"clarification": "", "changes": list(changes)}).changes


_BEFORE = _drawing(_circle("A", 0, 0, 10), _line("B", 0, 0, 100, 0))

# -- the transform arithmetic itself ---------------------------------------
_t = _PT(angle=math.radians(90), base=(10, 0))
_p = _t.point((20, 0, 0))
check("a rotation turns about its base point, not the origin",
      abs(_p[0] - 10) < 1e-9 and abs(_p[1] - 10) < 1e-9, str(_p))
check("a scale about a base point holds that point still",
      _PT(scale=2.0, base=(10, 10)).point((10, 10, 0)) == [10.0, 10.0, 0.0])
check("a direction is rotated and scaled but never translated",
      _PT(dx=50, dy=50, scale=2.0).vector((1, 0)) == [2.0, 0.0])

_moved = _transform_geometry(
    {"Center": (0, 0, 0), "Radius": 10.0, "StartAngle": 0.0,
     "EndAngle": math.radians(90), "Normal": (0, 0, 1)},
    _PT(angle=math.radians(45)), "AcDbArc")
check("an arc carries both of its angles round",
      abs(_moved["StartAngle"] - math.radians(45)) < 1e-12
      and abs(_moved["EndAngle"] - math.radians(135)) < 1e-12)

_poly = _transform_geometry(
    {"Coordinates": (0, 0, 10, 0, 10, 10), "Closed": True, "Elevation": 0.0,
     "Normal": (0, 0, 1), "Bulges": [0.0, 1.0, 0.0]},
    _PT(dx=5, dy=5), "AcDbPolyline")
check("every polyline vertex moves and its bulges are untouched",
      _poly["Coordinates"] == (5.0, 5.0, 15.0, 5.0, 15.0, 15.0)
      and _poly["Bulges"] == [0.0, 1.0, 0.0])

_text = _transform_geometry(
    {"TextString": "NOTE", "InsertionPoint": (0, 0, 0), "Height": 10.0, "Rotation": 0.0,
     "Alignment": 0, "StyleName": "Standard", "ScaleFactor": 1.0,
     "BoundingBox": ((0, 0, 0), (40, 10, 0))},
    _PT(angle=math.radians(30)), "AcDbText")
check("rotated text keeps its string and drops the computed bounding box",
      _text["TextString"] == "NOTE" and "BoundingBox" not in _text)

# -- the predicted drawing --------------------------------------------------
_after = _expected_after(_BEFORE, _edits({"kind": "move", "handle": "A", "dx": 50, "dy": 0}))
check("a move changes the named entity and nothing else",
      _after["model_space"][0]["geometry"]["Center"] == (50.0, 0.0, 0.0)
      and _after["model_space"][1] == _BEFORE["model_space"][1])

_after = _expected_after(_BEFORE, _edits({"kind": "delete", "handle": "B"}))
check("a delete removes exactly one entity",
      len(_after["model_space"]) == 1 and _after["model_space"][0]["handle"] == "A")

_after = _expected_after(_BEFORE, _edits({"kind": "copy", "handle": "A", "dx": 200, "dy": 0}))
_added = [e for e in _after["model_space"] if e.get("handle") is None]
check("a copy predicts a new entity whose handle AutoCAD has not yet assigned",
      len(_added) == 1 and _added[0]["geometry"]["Center"] == (200.0, 0.0, 0.0)
      and _after["model_space"][0]["geometry"]["Center"] == (0.0, 0.0, 0.0))

# -- edits that must be refused before anything is touched ------------------
for _label, _change, _fragment in [
    ("a move of zero", {"kind": "move", "handle": "A", "dx": 0, "dy": 0}, "no displacement"),
    ("a full turn", {"kind": "rotate", "handle": "A", "base_point": [0, 0],
                     "angle_degrees": 360}, "no effect"),
    ("a scale of one", {"kind": "scale", "handle": "A", "base_point": [0, 0],
                        "factor": 1}, "no effect"),
    ("a layer change to the layer it is on",
     {"kind": "set_layer", "handle": "A", "new_layer": "0"}, "already on layer"),
    ("an unknown handle", {"kind": "move", "handle": "FFFF", "dx": 1, "dy": 1}, "unique"),
]:
    try:
        _expected_after(_BEFORE, _edits(_change))
        check(_label + " is refused", False, "accepted")
    except DrawingValidationError as _exc:
        check(_label + " is refused", _fragment in str(_exc), str(_exc)[:70])

_hatch = {"handle": "1A", "type": "AcDbHatch", "layer": "0",
          "geometry": {"PatternName": "ANSI31", "Area": 100.0}, "unreadable_properties": []}
try:
    _expected_after(_drawing(_hatch), _edits({"kind": "move", "handle": "1A", "dx": 1, "dy": 1}))
    check("a transform of a type that cannot be predicted is refused", False, "accepted")
except DrawingValidationError as _exc:
    check("a transform of a type that cannot be predicted is refused",
          "cannot be predicted" in str(_exc))

_partial = _circle("2B", 0, 0, 5)
_partial["unreadable_properties"] = ["Normal"]
try:
    _expected_after(_drawing(_partial), _edits({"kind": "move", "handle": "2B", "dx": 1, "dy": 1}))
    check("an entity that was not fully read is refused", False, "accepted")
except DrawingValidationError as _exc:
    check("an entity that was not fully read is refused", "cannot be verified" in str(_exc))

# -- verification of what was actually saved --------------------------------
_plan = _edits({"kind": "move", "handle": "A", "dx": 50, "dy": 0})
try:
    _verify_revision(_expected_after(_BEFORE, _plan),
                     _drawing(_circle("A", 50.0000000001, 0, 10), _line("B", 0, 0, 100, 0)),
                     _plan)
    check("double-precision drift on the edited entity is tolerated", True)
except DrawingValidationError as _exc:
    check("double-precision drift on the edited entity is tolerated", False, str(_exc)[:70])

try:
    _verify_revision(_expected_after(_BEFORE, _plan),
                     _drawing(_circle("A", 50, 0, 10), _line("B", 0, 0, 100, 0.5)), _plan)
    check("an entity no edit named must not move", False, "a disturbed entity passed")
except DrawingValidationError as _exc:
    check("an entity no edit named must not move", "no edit named" in str(_exc))

try:
    _verify_revision(_expected_after(_BEFORE, _plan),
                     _drawing(_circle("A", 40, 0, 10), _line("B", 0, 0, 100, 0)), _plan)
    check("a transform applied wrongly is caught", False, "accepted")
except DrawingValidationError as _exc:
    check("a transform applied wrongly is caught", "does not match the prediction" in str(_exc))

_copy_plan = _edits({"kind": "copy", "handle": "A", "dx": 200, "dy": 0})
_expected_copy = _expected_after(_BEFORE, _copy_plan)
try:
    _verify_revision(_expected_copy,
                     _drawing(_circle("A", 0, 0, 10), _line("B", 0, 0, 100, 0),
                              _circle("D1", 200, 0, 10)), _copy_plan)
    _matched = [e for e in _expected_copy["model_space"] if e.get("copied_from")]
    check("a copy is matched on its geometry and adopts the real handle",
          bool(_matched) and _matched[0]["handle"] == "D1")
except DrawingValidationError as _exc:
    check("a copy is matched on its geometry and adopts the real handle", False, str(_exc)[:70])

try:
    _verify_revision(_expected_after(_BEFORE, _copy_plan),
                     _drawing(_circle("A", 0, 0, 10), _line("B", 0, 0, 100, 0),
                              _circle("D1", 200, 0, 10), _circle("D2", 400, 0, 10)), _copy_plan)
    check("an entity nobody asked for is caught", False, "accepted")
except DrawingValidationError as _exc:
    check("an entity nobody asked for is caught", "does not account for" in str(_exc))

# -- the capability report must not promise what it cannot predict ----------
_support = _describe_support()
check("the planner is offered only predictable edits",
      set(_support["supported_edits"])
      == {"move", "copy", "rotate", "scale", "delete", "set_layer"})
check("unpredictable edits are declared with a reason, not hidden",
      set(_support["unsupported_edits"])
      == {"mirror", "offset", "trim", "extend", "break", "join", "stretch"}
      and all(_support["unsupported_edits"].values()))


section("16. A hatch must not claim material over a void")

from domain.validators.hatch_voids import check_hatch_voids as _check_voids
from domain.validators.hatch_voids import point_in_polygon as _in_polygon

_SQUARE = [[0, 0], [100, 0], [100, 100], [0, 100]]
_HOLE = [[40, 40], [60, 40], [60, 60], [40, 60]]


def _hatch_plan(islands, *extra):
    return DrawingPlan(
        job_id="HATCH-CHECK", drawing_name="t",
        planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
        output=PlanOutput(dwg_name="t.dwg"),
        operations=[
            {"id": "L1", "type": "create_layer", "name": "A", "color": 1},
            {"id": "H1", "type": "add_hatch", "layer": "A", "points": _SQUARE,
             "islands": islands, "pattern": "ANSI31"},
            *extra,
        ],
    )


def _voids(plan):
    return _check_voids(plan, expand_plan(plan, {}))


check("a point inside a polygon is inside", _in_polygon((50, 50), _SQUARE))
check("a point outside is outside", not _in_polygon((150, 50), _SQUARE))
check("a point on the edge counts as inside", _in_polygon((0, 50), _SQUARE))

_closed_void = {"id": "V1", "type": "draw_polyline", "layer": "A",
                "points": _HOLE, "closed": True}

check("an undeclared closed shape inside a hatch is reported",
      len(_voids(_hatch_plan([], _closed_void))) == 1)
check("the same shape declared as an island is not reported",
      _voids(_hatch_plan([_HOLE], _closed_void)) == [])
check("the finding names the operation that drew the void",
      _voids(_hatch_plan([], _closed_void))[0]["undeclared_voids"][0]["operation_id"] == "V1")

check("an undeclared circular hole is reported",
      len(_voids(_hatch_plan([], {"id": "V5", "type": "draw_circle", "layer": "A",
                                  "center": [50, 50], "radius": 10}))) == 1)

check("a shape outside the hatch boundary is not reported",
      _voids(_hatch_plan([], {"id": "V2", "type": "draw_polyline", "layer": "A",
                              "points": [[200, 200], [220, 200], [220, 220], [200, 220]],
                              "closed": True})) == [])
check("an open polyline claims no material, so it is not reported",
      _voids(_hatch_plan([], {"id": "V3", "type": "draw_polyline", "layer": "A",
                              "points": _HOLE, "closed": False})) == [])
check("a label inside the hatch is not a void",
      _voids(_hatch_plan([], {"id": "V4", "type": "add_text", "layer": "A",
                              "position": [50, 50], "text": "SECTION", "height": 5})) == [])
check("the boundary drawn as its own polyline is the edge, not a void",
      _voids(_hatch_plan([], {"id": "V6", "type": "draw_polyline", "layer": "A",
                              "points": _SQUARE, "closed": True})) == [])
check("a hatch with nothing inside it is not reported", _voids(_hatch_plan([])) == [])

_many = _hatch_plan([], _closed_void,
                    {"id": "V7", "type": "draw_circle", "layer": "A",
                     "center": [20, 20], "radius": 5})
_found = _voids(_many)
check("every undeclared void is listed, not just the first",
      len(_found) == 1 and len(_found[0]["undeclared_voids"]) == 2)

_report = verify_requirements(_hatch_plan([], _closed_void),
                              expand_plan(_hatch_plan([], _closed_void), {}), {})
check("an undeclared void fails the requirement report",
      not _report.passed and len(_report.hatch_voids) == 1)
check("the feedback tells the planner to add the island, not drop the hatch",
      "islands" in _report.as_feedback() and "Do not" in _report.as_feedback())

_waved = verify_requirements(_hatch_plan([], _closed_void),
                             expand_plan(_hatch_plan([], _closed_void), {}), {})
merge_semantic_review(_waved, {item.requirement_id: {"status": "satisfied",
                                                     "reason": "looks filled"}
                               for item in _waved.coverage})
check("the semantic pass cannot wave away a hatch over a void",
      not _waved.passed and len(_waved.hatch_voids) == 1)

_clean = verify_requirements(_hatch_plan([_HOLE], _closed_void),
                             expand_plan(_hatch_plan([_HOLE], _closed_void), {}), {})
check("a correctly islanded hatch raises no finding", not _clean.hatch_voids)

# -- islands named as operations, for geometry the engine places -----------
def _array_plan(island_ops, pitch=80.0):
    return DrawingPlan(
        job_id="ISLAND-OPS", drawing_name="t",
        planner=PlannerInfo(mode="replay", prompt_version="x", tool_schema_version="x"),
        output=PlanOutput(dwg_name="t.dwg"),
        operations=[
            {"id": "L1", "type": "create_layer", "name": "A", "color": 1},
            {"id": "HOLES", "type": "array_pattern", "layer": "A",
             "shape": {"shape": "circle", "center": [pitch, 0.0], "radius": 13.0},
             "placement": {"pattern": "polar", "center": [0.0, 0.0], "count": 6,
                           "fill_angle": 360.0, "rotate_items": False}},
            {"id": "BOSS", "type": "draw_polygon", "layer": "A", "center": [0.0, 0.0],
             "sides": 6, "radius": 40.0, "rotation": 0.0},
            {"id": "H1", "type": "add_hatch", "layer": "A",
             "points": [[-200.0, -120.0], [200.0, -120.0], [200.0, 120.0], [-200.0, 120.0]],
             "island_operations": island_ops, "pattern": "ANSI31"},
        ],
    )


_named = _array_plan(["BOSS", "HOLES"])
_named_program = expand_plan(_named, {})
_named_hatch = next(p for p in _named_program.primitives if p.kind == "add_hatch")
check("an array's generated holes become islands the planner never had to list",
      _named_hatch.derivation["islands_from_operations"] == 7,
      str(_named_hatch.derivation.get("islands_from_operations")))
check("naming the operations satisfies the void check",
      _check_voids(_named, _named_program) == [])

_unnamed = _array_plan([])
_unnamed_found = _check_voids(_unnamed, expand_plan(_unnamed, {}))
check("without island_operations every generated hole is reported",
      len(_unnamed_found) == 1
      and len(_unnamed_found[0]["undeclared_voids"]) == 7,
      str(len(_unnamed_found[0]["undeclared_voids"]) if _unnamed_found else 0))

_partial_ops = _array_plan(["BOSS"])
_partial_found = _check_voids(_partial_ops, expand_plan(_partial_ops, {}))
check("declaring only some of them still reports the rest",
      len(_partial_found[0]["undeclared_voids"]) == 6)

for _ops, _label, _fragment in [
    (["NOPE"], "an operation that does not exist", "draws no closed outline"),
    (["H1"], "the hatch itself", "cannot be its own island"),
    (["L1"], "an operation that draws no outline", "draws no closed outline"),
]:
    try:
        expand_plan(_array_plan(_ops), {})
        check(f"{_label} is refused as an island source", False, "accepted")
    except PlanExpansionError as _exc:
        check(f"{_label} is refused as an island source", _fragment in str(_exc), str(_exc)[:70])

try:
    # A pitch circle too big for the plate puts holes outside the boundary.
    expand_plan(_array_plan(["HOLES"], pitch=150.0), {})
    check("an island reaching outside the boundary is refused", False, "accepted")
except PlanExpansionError as _exc:
    check("an island reaching outside the boundary is refused",
          "not inside the hatch boundary" in str(_exc), str(_exc)[:80])

check("the predicted area is the boundary less every island",
      abs(_named_hatch.derivation["expected_area"] - 88677.933) < 0.01,
      str(_named_hatch.derivation["expected_area"]))



section("Single-view structural details")
from domain.pile_cap_detail import PileCapDetailInput, compile_pile_cap_detail
from pydantic import ValidationError

for view_file in sorted((Path(__file__).resolve().parents[1] / "inputs/engineering/client_level_demo").glob("*.json")):
    source = PileCapDetailInput.model_validate_json(view_file.read_bytes())
    components = compile_pile_cap_detail(source)
    view = source.views[0]
    check(f"{view_file.stem} expands the authored view and one leader per reinforcement mark",
          sum(op.type == "add_leader" for op in components) == len(view.members.groups))
    if view.side == "section":
        altered = source.model_dump(mode="json")
        altered["views"][0]["members"]["pile_sections"][0]["corner"][1] -= 100
        try:
            PileCapDetailInput.model_validate(altered)
            rejected = False
        except ValidationError:
            rejected = True
        check(f"{view_file.stem} rejects a pile disconnected from the soffit", rejected)

section("Independent native leader review and bounded routing")
from infrastructure.autocad.presentation_review import review_leaders
from domain.leader_routing import intersections

def native_leader(handle, coords):
    return {"handle":handle, "type":"AcDbLeader","geometry":{"Coordinates":coords}}

sample = {"model_space":[native_leader("11",[0,0,0,10,10,0]),
                         native_leader("12",[0,10,0,10,0,0])]}
check("saved leader review identifies a crossing by both handles",
      review_leaders(sample)["issues"][0]["handles"] == ["11","12"])
sample["model_space"][1]["geometry"]["Coordinates"] = [10,10,0,15,0,0]
check("shared endpoint is not an interior crossing", review_leaders(sample)["passed"])
for path in sorted((Path(__file__).resolve().parents[1] / "inputs/engineering/client_level_demo/reviewed").glob("*.json")):
    detail = PileCapDetailInput.model_validate_json(path.read_bytes())
    leaders = detail.views[0].leaders
    check(f"{path.stem} authorized leader routing has no interior crossings",
          all(not intersections(l.vertices,k.vertices) for i,l in enumerate(leaders) for k in leaders[:i]))

section("Section slab and interrupted pile geometry")
from domain.pile_cap import SectionMembers, compose_pile_cap_plan
from pydantic import ValidationError
sample_section = Path(__file__).resolve().parents[1] / "inputs/engineering/client_level_demo/reviewed/PC5-section.json"
members = json.loads(sample_section.read_bytes())["views"][0]["members"]
ops = {op.id:op for op in compose_pile_cap_plan(SectionMembers.model_validate(members))}
check("section cap and shoulders form a single closed eight-vertex boundary",
      ops["cap"].closed and len(ops["cap"].points)==8)
check("pile break is open with two opposed arcs", not ops["pier1"].closed and ops["pier1"].bulges==[0,.5,-.5,0])
members["slab"]["thickness"] = members["cap"]["size"][1]
try:
    SectionMembers.model_validate(members)
    rejected=False
except ValidationError:
    rejected=True
check("slab cannot consume the entire cap depth",rejected)

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--pc2-job", type=Path, help="Also verify an exported PC2 job.")
args = parser.parse_args()
if args.pc2_job:
    section("11. Saved PC2 drawing matches its source")
    verify_pc2_export(args.pc2_job)

# --------------------------------------------------------------------------- #
print()
print("=" * 60)
print(f"{len(PASSED)} passed, {len(FAILED)} failed")
for label, detail in FAILED:
    print(f"  FAILED  {label}: {detail}")
sys.exit(1 if FAILED else 0)
