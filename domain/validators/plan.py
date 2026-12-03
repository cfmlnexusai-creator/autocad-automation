"""Deterministic plan validation -- the gate between the AI and AutoCAD.

Schema validation alone does not make a drawing correct, so these checks go
further: operation dependencies, layer declarations, dataset references, field
existence, coordinate sanity and drawing standards.

Geometry checks are deliberately conservative. Overlapping entities are normal
in CAD (a tag sits on top of a column, a grid line crosses everything), so
overlap is never treated as an error by itself.
"""

from __future__ import annotations

import math
from typing import Any

from domain.tables import resolved_column_widths, resolved_row_height
from domain.models import (
    COLUMNAR_OPERATIONS,
    DATA_DRIVEN_OPERATIONS,
    DrawingPlan,
    NormalizedDataset,
    ValidationIssue,
    ValidationReport,
)

#: Beyond this, a coordinate is almost always a unit mix-up rather than a drawing.
MAX_COORDINATE_MM = 1_000_000.0
MAX_PRIMITIVES = 20_000

CHECKS = [
    "schema_version",
    "operation_ids_unique",
    "dependencies_resolvable",
    "layers_declared",
    "datasets_declared",
    "dataset_fields_exist",
    "coordinates_finite",
    "coordinates_in_range",
    "dimensions_positive",
    "text_not_empty",
    "clarification_consistency",
    "drawing_standards",
    "size_limits",
]


def _issue(
    sev: str, code: str, message: str, op_id: str | None = None, **context
) -> ValidationIssue:
    return ValidationIssue(
        severity=sev, code=code, message=message, operation_id=op_id, **context
    )


def _numbers(value: Any):
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        yield float(value)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _numbers(v)


#: Operation fields that carry a position the drawing extends to.
_POINT_FIELDS = ("start", "end", "center", "position", "corner1", "corner2", "dim_line")


def _plan_extent(plan, datasets: dict, standards: dict | None = None
                 ) -> tuple[float, float, float, float] | None:
    """Approximate bounding box of everything the plan draws.

    Explicit coordinates are read directly; data-driven operations contribute
    the min/max of the dataset fields they use.
    """
    xs: list[float] = []
    ys: list[float] = []

    for op in plan.operations:
        for field in _POINT_FIELDS:
            point = getattr(op, field, None)
            if isinstance(point, list) and len(point) >= 2:
                xs.append(float(point[0]))
                ys.append(float(point[1]))
        points = getattr(op, "points", None)
        if isinstance(points, list):
            for point in points:
                if isinstance(point, list) and len(point) >= 2:
                    xs.append(float(point[0]))
                    ys.append(float(point[1]))

        if op.type in COLUMNAR_OPERATIONS:
            # A table's extent comes from its own layout, not from the data:
            # the dataset holds values, not positions.
            dataset = datasets.get(op.dataset)
            rows = len(dataset.records) if dataset else 0
            if op.max_rows:
                rows = min(rows, op.max_rows)
            width = sum(resolved_column_widths(
                op, dataset.records[:op.max_rows] if dataset else []))
            row_height = resolved_row_height(op, standards)
            height = rows * row_height + (op.header_height or row_height)
            xs.extend([op.origin[0], op.origin[0] + width])
            ys.extend([op.origin[1], op.origin[1] + (-height if op.origin_anchor == "top_left" else height)])
            continue

        if op.type in DATA_DRIVEN_OPERATIONS:
            dataset = datasets.get(op.dataset)
            if dataset is None:
                continue
            if op.type == "draw_lines_from_data":
                for record in dataset.records:
                    for number in (1, 2):
                        x_field = getattr(op, f"x{number}_field")
                        y_field = getattr(op, f"y{number}_field")
                        x = record.get(x_field) if x_field else getattr(op, f"x{number}")
                        y = record.get(y_field) if y_field else getattr(op, f"y{number}")
                        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                            xs.append(float(x))
                            ys.append(float(y))
                continue
            pairs = [(getattr(op, "x_field", None), getattr(op, "y_field", None))]
            for x_field, y_field in pairs:
                if not x_field or not y_field:
                    continue
                for record in dataset.records:
                    x, y = record.get(x_field), record.get(y_field)
                    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
                        if op.type == "draw_grid_from_data":
                            dx = op.extension if op.axis in ("y", "both") else 0
                            dy = op.extension if op.axis in ("x", "both") else 0
                            xs.extend((x - dx, x + dx))
                            ys.extend((y - dy, y + dy))
                        else:
                            xs.append(float(x))
                            ys.append(float(y))

    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def validate_plan(
    plan: DrawingPlan,
    datasets: dict[str, NormalizedDataset] | None = None,
    standards: dict | None = None,
) -> ValidationReport:
    datasets = datasets or {}
    standards = standards or {}
    issues: list[ValidationIssue] = []

    if plan.schema_version != "2.0":
        issues.append(
            _issue("error", "UNSUPPORTED_SCHEMA", f"plan schema {plan.schema_version} unsupported")
        )

    # --- clarification --------------------------------------------------- #
    if plan.requires_clarification:
        if not plan.clarification_questions:
            issues.append(
                _issue(
                    "error",
                    "CLARIFICATION_WITHOUT_QUESTIONS",
                    "requires_clarification is set but no questions were given",
                )
            )
    elif not plan.operations:
        issues.append(
            _issue("error", "EMPTY_PLAN", "plan contains no operations and asks nothing")
        )

    # --- ids and dependencies -------------------------------------------- #
    seen: set[str] = set()
    for op in plan.operations:
        if op.id in seen:
            issues.append(_issue("error", "DUPLICATE_OPERATION_ID", f"id {op.id!r} reused", op.id))
        seen.add(op.id)
    for index, op in enumerate(plan.operations):
        earlier = {o.id for o in plan.operations[:index]}
        for dep in op.depends_on:
            if dep not in seen:
                issues.append(
                    _issue("error", "UNKNOWN_DEPENDENCY", f"depends on unknown {dep!r}", op.id)
                )
            elif dep not in earlier:
                issues.append(
                    _issue(
                        "error",
                        "DEPENDENCY_ORDER",
                        f"depends on {dep!r}, which is scheduled later",
                        op.id,
                    )
                )

    # --- layers ----------------------------------------------------------- #
    declared = {op.name for op in plan.operations if op.type == "create_layer"}
    for op in plan.operations:
        if op.type == "create_layer":
            continue
        for parameter in ("layer", "layer_text", "layer_title"):
            layer = getattr(op, parameter, None)
            if layer and layer not in declared:
                issues.append(
                    _issue("error", "LAYER_NOT_DECLARED",
                           f"layer {layer!r} must be created by a create_layer operation",
                           op.id, operation_type=op.type, parameter=parameter)
                )

    bad_chars = set('<>/\\":;?*|,=`')
    for name in declared:
        if set(name) & bad_chars:
            issues.append(
                _issue("error", "ILLEGAL_LAYER_NAME", f"layer {name!r} contains illegal characters")
            )
        elif len(name) > 31:
            issues.append(_issue("error", "ILLEGAL_LAYER_NAME", f"layer {name!r} is too long"))

    # --- datasets ---------------------------------------------------------- #
    for op in plan.operations:
        if op.type not in DATA_DRIVEN_OPERATIONS:
            continue
        name = op.dataset
        if name not in plan.datasets:
            issues.append(
                _issue("error", "DATASET_NOT_DECLARED", f"dataset {name!r} not in plan.datasets", op.id)
            )
        dataset = datasets.get(name)
        if dataset is None:
            issues.append(
                _issue(
                    "error",
                    "DATASET_MISSING",
                    f"dataset {name!r} was never produced by get_normalized_data",
                    op.id,
                        operation_type=op.type, parameter="dataset", dataset=name,
                        expected=f"one of {sorted(datasets)}",
                )
            )
            continue
        available = set(dataset.field_names)
        for attr in ("x_field", "y_field", "width_field", "height_field", "radius_field",
                     "diameter_field", "text_field",
                     "x1_field", "y1_field", "x2_field", "y2_field"):
            field = getattr(op, attr, None)
            if field and field not in available:
                issues.append(
                    _issue(
                        "error",
                        "DATASET_FIELD_MISSING",
                        f"{attr}={field!r} is not a field of this dataset.",
                        op.id,
                        operation_type=op.type,
                        parameter=attr,
                        dataset=name,
                        available_fields=sorted(available),
                        expected=(
                            "one of the dataset's own fields, or draw_table_from_data "
                            "if you need positions a schedule does not carry"
                        ),
                    )
                )
            elif field and attr != "text_field" and next(
                f for f in dataset.fields if f.field == field
            ).kind != "number":
                issues.append(_issue(
                    "error", "DATASET_FIELD_TYPE", f"{field!r} is a text field.", op.id,
                    operation_type=op.type, parameter=attr, dataset=name,
                    available_fields=sorted(available), expected="a numeric field",
                ))

        # A table names its fields per column rather than in *_field attributes.
        if op.type in COLUMNAR_OPERATIONS:
            headings = [c.heading for c in op.columns]
            if len(set(headings)) != len(headings):
                issues.append(
                    _issue("error", "DUPLICATE_TABLE_HEADING",
                           "two columns share a heading", op.id,
                           operation_type=op.type, parameter="columns")
                )
            for index, column in enumerate(op.columns):
                if column.field not in available:
                    issues.append(
                        _issue(
                            "error",
                            "DATASET_FIELD_MISSING",
                            f"column {index} ({column.heading!r}) reads "
                            f"{column.field!r}, which is not a field of this dataset.",
                            op.id,
                            operation_type=op.type,
                            parameter=f"columns[{index}].field",
                            dataset=name,
                            available_fields=sorted(available),
                            expected="one of the dataset's own fields",
                        )
                    )
            if op.max_rows is not None and op.max_rows < len(dataset.records):
                issues.append(
                    _issue(
                        "warning", "TABLE_ROWS_TRUNCATED",
                        f"max_rows={op.max_rows} drops "
                        f"{len(dataset.records) - op.max_rows} of {len(dataset.records)} "
                        "source records from the drawing",
                        op.id, operation_type=op.type, parameter="max_rows",
                        dataset=name, category="invalid_plan",
                    )
                )
            rows = len(dataset.records[:op.max_rows])
            far_x = op.origin[0] + sum(
                resolved_column_widths(op, dataset.records[:op.max_rows]))
            row_height = resolved_row_height(op, standards)
            height = rows * row_height + (op.header_height or row_height)
            far_y = op.origin[1] + (-height if op.origin_anchor == "top_left" else height)
            if max(abs(far_x), abs(far_y)) > MAX_COORDINATE_MM:
                issues.append(_issue(
                    "error", "TABLE_OUT_OF_RANGE", "Table extent exceeds drawing bounds.",
                    op.id, operation_type=op.type, parameter="origin",
                ))
        if op.type == "draw_circles_from_data" and not (
            op.radius_field or op.diameter_field or op.radius
        ):
            issues.append(
                _issue("error", "CIRCLE_SIZE_MISSING", "no radius, radius_field or diameter_field", op.id)
            )
        if not dataset.records:
            issues.append(
                _issue("warning", "DATASET_EMPTY", f"dataset {name!r} has no records", op.id)
            )
        if op.type == "draw_grid_from_data" and any(
            step.get("type") == "distinct"
            and not {op.x_field, op.y_field}.issubset(step.get("fields") or ())
            for step in dataset.transformations
        ):
            issues.append(_issue(
                "error", "GRID_SPAN_SOURCE_FILTERED",
                f"dataset {name!r} was reduced to distinct values without both grid axes. "
                "Use the complete point dataset with both X and Y fields. "
                "The grid operation deduplicates its axes and computes the entire span.",
                op.id, operation_type=op.type, parameter="dataset", dataset=name,
            ))

        # The payload check below only sees numbers the AI wrote. A coordinate
        # read from the client's file never appears there, so a source sheet in
        # metres, or one carrying a stray value, used to reach AutoCAD
        # unchallenged however far outside the drawing it fell.
        for attr in ("x_field", "y_field", "width_field", "height_field",
                     "radius_field", "diameter_field",
                     "x1_field", "y1_field", "x2_field", "y2_field"):
            field = getattr(op, attr, None)
            if not field or field not in available:
                continue
            for record in dataset.records:
                value = record.get(field)
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    continue
                if not math.isfinite(value):
                    issues.append(_issue(
                        "error", "NON_FINITE_VALUE",
                        f"dataset {name!r} source row {record.get('source_row')}: "
                        f"{attr}={field!r} is not a finite number",
                        op.id, operation_type=op.type, parameter=attr, dataset=name,
                    ))
                elif abs(float(value)) + (
                    op.extension if op.type == "draw_grid_from_data" and (
                        (attr == "x_field" and op.axis in ("y", "both"))
                        or (attr == "y_field" and op.axis in ("x", "both"))
                    ) else 0
                ) > MAX_COORDINATE_MM:
                    issues.append(_issue(
                        "error", "COORDINATE_OUT_OF_RANGE",
                        f"dataset {name!r} source row {record.get('source_row')}: "
                        f"{attr}={field!r} at {value:g} exceeds the drawing bounds "
                        f"{MAX_COORDINATE_MM:,.0f} {plan.units} -- check the units of "
                        "the source data, or set a field scale when normalizing it",
                        op.id, operation_type=op.type, parameter=attr, dataset=name,
                    ))
                    break

    # --- numeric sanity ----------------------------------------------------- #
    for op in plan.operations:
        payload = op.model_dump(exclude={"id", "type", "depends_on", "source", "comment"})
        for key, value in payload.items():
            for number in _numbers(value):
                if not math.isfinite(number):
                    issues.append(
                        _issue("error", "NON_FINITE_VALUE", f"{key} contains a non-finite number", op.id)
                    )
                elif abs(number) > MAX_COORDINATE_MM and key not in ("rotation",):
                    issues.append(
                        _issue(
                            "error",
                            "COORDINATE_OUT_OF_RANGE",
                            f"{key}={number:g} exceeds {MAX_COORDINATE_MM:,.0f} "
                            f"-- check the units of the source data",
                            op.id,
                        )
                    )
        if op.type == "draw_rectangle":
            if abs(op.corner1[0] - op.corner2[0]) < 1e-9 or abs(op.corner1[1] - op.corner2[1]) < 1e-9:
                issues.append(
                    _issue("error", "DEGENERATE_RECTANGLE", "rectangle has zero width or height", op.id)
                )
        if op.type == "draw_line" and op.start[:2] == op.end[:2]:
            issues.append(_issue("error", "DEGENERATE_LINE", "line has zero length", op.id))
        if op.type == "draw_arc" and abs(op.end_angle - op.start_angle) < 1e-9:
            issues.append(_issue("error", "DEGENERATE_ARC", "arc has zero sweep", op.id))
        if op.type == "add_text" and not op.text.strip():
            issues.append(_issue("error", "EMPTY_TEXT", "text is blank", op.id))

    # --- drawing standards --------------------------------------------------- #
    min_text = float(standards.get("min_text_height_mm", 0) or 0)
    max_text = float(standards.get("max_text_height_mm", 0) or 0)
    for op in plan.operations:
        height = getattr(op, "height", None) or getattr(op, "text_height", None)
        if height is None:
            continue
        if min_text and height < min_text:
            issues.append(
                _issue("warning", "TEXT_BELOW_STANDARD",
                       f"text height {height:g} is below the standard minimum {min_text:g}", op.id)
            )
        if max_text and height > max_text:
            issues.append(
                _issue("warning", "TEXT_ABOVE_STANDARD",
                       f"text height {height:g} is above the standard maximum {max_text:g}", op.id)
            )

    # Absolute limits say nothing about legibility: 150 mm text is right on a
    # 30 m building and absurd on a 240 mm plate. Check the proportion too.
    extent = _plan_extent(plan, datasets, standards)
    if extent:
        diagonal = math.hypot(extent[2] - extent[0], extent[3] - extent[1])
        if diagonal > 0:
            for op in plan.operations:
                height = getattr(op, "height", None) or getattr(op, "text_height", None)
                if not height:
                    continue
                ratio = height / diagonal
                if ratio > 0.08:
                    issues.append(
                        _issue(
                            "warning", "TEXT_OUT_OF_SCALE",
                            f"text height {height:g} is {ratio:.0%} of the drawing's "
                            f"{diagonal:,.0f} {plan.units} diagonal and will swamp it; "
                            f"around {diagonal * 0.025:,.0f} would suit this drawing",
                            op.id,
                        )
                    )
                elif ratio < 0.002:
                    issues.append(
                        _issue(
                            "warning", "TEXT_OUT_OF_SCALE",
                            f"text height {height:g} is {ratio:.2%} of the drawing's "
                            f"{diagonal:,.0f} {plan.units} diagonal and will be unreadable",
                            op.id,
                        )
                    )

    # --- size limits ---------------------------------------------------------- #
    estimated = 0
    for op in plan.operations:
        if op.type in COLUMNAR_OPERATIONS:
            dataset = datasets.get(op.dataset)
            rows = len(dataset.records[:op.max_rows]) if dataset else 0
            columns = len(op.columns)
            estimated += (rows + 1) * columns + rows + columns + 5
        elif op.type in DATA_DRIVEN_OPERATIONS:
            dataset = datasets.get(op.dataset)
            multiplier = 2 if op.type == "draw_grid_from_data" and op.axis == "both" else 1
            estimated += multiplier * len(dataset.records) if dataset else 0
        elif op.type != "create_layer":
            estimated += 1
    if estimated > MAX_PRIMITIVES:
        issues.append(
            _issue("error", "TOO_MANY_ENTITIES",
                   f"plan would create about {estimated} entities, over the {MAX_PRIMITIVES} limit")
        )

    return ValidationReport(
        job_id=plan.job_id,
        plan_hash=plan.plan_hash(),
        passed=not any(i.severity == "error" for i in issues),
        checks_run=CHECKS,
        issues=issues,
    )
