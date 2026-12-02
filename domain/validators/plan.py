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

from domain.models import (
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


def _issue(sev: str, code: str, message: str, op_id: str | None = None) -> ValidationIssue:
    return ValidationIssue(severity=sev, code=code, message=message, operation_id=op_id)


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


def _plan_extent(plan, datasets: dict) -> tuple[float, float, float, float] | None:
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

        if op.type in DATA_DRIVEN_OPERATIONS:
            dataset = datasets.get(op.dataset)
            if dataset is None:
                continue
            for record in dataset.records:
                x, y = record.get(op.x_field), record.get(op.y_field)
                if isinstance(x, (int, float)) and isinstance(y, (int, float)):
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
        layer = getattr(op, "layer", None)
        if op.type == "create_layer" or layer is None:
            continue
        if layer not in declared:
            issues.append(
                _issue(
                    "error",
                    "LAYER_NOT_DECLARED",
                    f"layer {layer!r} is used but never created by a create_layer operation",
                    op.id,
                )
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
                )
            )
            continue
        available = set(dataset.field_names)
        for attr in ("x_field", "y_field", "width_field", "height_field", "radius_field",
                     "diameter_field", "text_field"):
            field = getattr(op, attr, None)
            if field and field not in available:
                issues.append(
                    _issue(
                        "error",
                        "DATASET_FIELD_MISSING",
                        f"{attr}={field!r} is not in dataset {name!r} (has {sorted(available)})",
                        op.id,
                    )
                )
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
    extent = _plan_extent(plan, datasets)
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
        if op.type in DATA_DRIVEN_OPERATIONS:
            dataset = datasets.get(op.dataset)
            estimated += len(dataset.records) if dataset else 0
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
