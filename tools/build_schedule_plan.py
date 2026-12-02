"""Build a bar-bending-schedule plan deterministically, without the AI.

This exists for verification and for debugging the table engine: it produces
exactly the plan the AI is expected to produce for a schedule, so the CAD path
can be exercised and checked without spending an API request.

It is a developer tool, not a drawing generator: it hardcodes nothing about
pile caps, and the column list is supplied on the command line or defaulted
from whatever fields the dataset actually has.

    python tools/build_schedule_plan.py --input sample-inputs/inputs/pc2_bar_schedule.json
    python main.py execute --plan outputs/<JOB-ID>/drawing_plan.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from application.services.dataset_service import DatasetStore  # noqa: E402
from application.services.plan_service import PlanService  # noqa: E402
from application.workflows.drawing_workflow import new_job_id  # noqa: E402
from config.settings import VERSIONS, Settings  # noqa: E402
from domain.models import (  # noqa: E402
    CoverageSpec,
    DrawingPlan,
    FieldMapping,
    PlannerInfo,
    PlanOutput,
    Requirement,
)
from domain.validators import validate_dataset  # noqa: E402
from infrastructure.files import normalize, reader_for  # noqa: E402

#: Columns to show when the caller does not say. Field names here are the
#: normalised ones produced below; anything the dataset lacks is skipped.
DEFAULT_COLUMNS = [
    ("mark", "Bar Mark", "center"),
    ("designation", "Designation", "center"),
    ("diameter", "Diameter", "right"),
    ("member_count", "Member Count", "right"),
    ("bars_per_member", "Bars Per Member", "right"),
    ("total_bars", "Total Bars", "right"),
    ("cut_length", "Cut Length", "right"),
    ("shape_code", "Shape Code", "center"),
]

#: Source header -> (normalised field, kind, role). Identifier columns are read
#: as text so values like "04" keep their leading zero.
FIELD_MAP = [
    ("bar_mark", "mark", "text", "identifier"),
    ("bar_designation", "designation", "text", "label"),
    ("diameter_mm", "diameter", "number", "dimension"),
    ("member_count", "member_count", "number", "other"),
    ("bars_per_member", "bars_per_member", "number", "other"),
    ("total_bars", "total_bars", "number", "other"),
    ("cut_length_mm", "cut_length", "number", "dimension"),
    ("shape_code", "shape_code", "text", "label"),
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--sheet", default="bars")
    parser.add_argument("--member", default=None, help="Defaults to the file's member field.")
    parser.add_argument("--row-height", type=float, default=40.0)
    parser.add_argument("--text-height", type=float, default=12.0)
    parser.add_argument("--column-width", type=float, default=150.0)
    parser.add_argument("--job-id", default=None)
    args = parser.parse_args(argv)

    settings = Settings.load()
    job_id = args.job_id or new_job_id("SCHED")
    source = Path(args.input)

    raw = json.loads(source.read_text(encoding="utf-8"))
    member = args.member or raw.get("member") or source.stem.upper()

    rows = reader_for(str(source)).rows(str(source), args.sheet)
    headers = [str(h).strip() for h in rows[0]]

    fields = [
        FieldMapping(field=field, source_header=header, kind=kind, role=role)
        for header, field, kind, role in FIELD_MAP
        if header in headers
    ]
    if not fields:
        print(f"  none of the expected headers are in {source.name}: {headers}")
        return 1

    dataset = normalize(
        name="bars", source_file=str(source), sheet=args.sheet, rows=rows,
        header_row=1, fields=fields,
    )
    report = validate_dataset(dataset)
    print(f"  dataset: {len(dataset.records)} records, {len(dataset.skipped)} skipped, "
          f"validation {'passed' if report.passed else 'FAILED'}")
    for issue in report.issues[:10]:
        print(f"    {issue.severity:<8}{issue.code}: {issue.message[:70]}")
    if not report.passed:
        return 1

    DatasetStore(settings.outputs_dir).save(job_id, dataset)

    present = {f.field for f in fields}
    columns = [
        {"field": f, "heading": h, "width": args.column_width, "align": a,
         "heading_width_factor": 0.75 if f == "bars_per_member" else 1.0}
        for f, h, a in DEFAULT_COLUMNS
        if f in present
    ]
    title = f"{member} BAR BENDING SCHEDULE"
    subtitle = "SOURCE SCHEDULE - FOR REVIEW"

    plan = DrawingPlan(
        job_id=job_id,
        drawing_name=f"{member} Bar Bending Schedule",
        units="mm",
        standards_version=VERSIONS["standards"],
        source_files=[str(source)],
        datasets=["bars"],
        user_prompt=(
            f"Deterministically built {member} bar bending schedule "
            "(tools/build_schedule_plan.py, no AI)."
        ),
        requirements=[
            Requirement(
                id="R1",
                text=f"Every source record appears with the requested fields and labels",
                kind="data_coverage",
                table={"dataset": "bars", "fields": [c["field"] for c in columns],
                       "headings": [c["heading"] for c in columns],
                       "title": title, "subtitle": subtitle, "origin": (0, 0),
                       "column_widths": [args.column_width] * len(columns),
                       "row_height": args.row_height, "text_height": args.text_height,
                       "full_grid": True},
            ),
            Requirement(
                id="R2",
                text="The table is ruled with borders and separators",
                kind="geometry",
                coverage=CoverageSpec(dataset="bars", mode="at_least_one",
                                      entity_kinds=["draw_line"]),
            ),
        ],
        operations=[
            {"id": "L1", "type": "create_layer", "name": "S-TABLE", "color": 7,
             "satisfies": []},
            {"id": "L2", "type": "create_layer", "name": "S-TEXT", "color": 2,
             "satisfies": []},
            {"id": "L3", "type": "create_layer", "name": "S-TITLE", "color": 3,
             "satisfies": []},
            {
                "id": "T1",
                "type": "draw_table_from_data",
                "dataset": "bars",
                "origin": [0.0, 0.0],
                "columns": columns,
                "row_height": args.row_height,
                "header_height": args.row_height,
                "text_height": args.text_height,
                "cell_padding": 5.0,
                "layer": "S-TABLE",
                "layer_text": "S-TEXT",
                "layer_title": "S-TITLE",
                "title": title,
                "subtitle": subtitle,
                "title_height": args.text_height,
                "satisfies": ["R1", "R2"],
                "source": {
                    "kind": "input_file",
                    "file": str(source),
                    "dataset": "bars",
                    "note": "values copied from the source schedule; no geometry inferred",
                },
            },
        ],
        planner=PlannerInfo(
            mode="replay",
            model=None,
            prompt_version="deterministic-tool",
            tool_schema_version=VERSIONS["tool_schema"],
        ),
        output=PlanOutput(dwg_name=f"{member}-bar-schedule-{job_id}.dwg"),
    )

    path = PlanService(settings).save(plan)
    print(f"  plan:    {path}")
    print(f"  columns: {len(columns)}  rows: {len(dataset.records)}  "
          f"cells: {len(columns) * len(dataset.records)}")
    print()
    print(f"  python main.py validate --plan {path}")
    print(f"  python main.py execute --plan {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
