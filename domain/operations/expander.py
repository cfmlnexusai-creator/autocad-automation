"""Plan -> execution program.

Every operation becomes one or more primitives with explicit numbers. This is
the step that guarantees drawing accuracy: a ``*_from_data`` operation is
unrolled here, in Python, reading the client's own values out of the normalised
dataset. The model never supplies those coordinates and never does the
arithmetic.
"""

from __future__ import annotations

from domain.exceptions import PlanExpansionError
from domain.geometry import cluster_values, rectangle_from_corners, rectangle_vertices
from domain.tables import layout_for_table
from domain.models import (
    DrawingPlan,
    ExecutionProgram,
    NormalizedDataset,
    PrimitiveOp,
)


def _num(record: dict, field: str, dataset_name: str, row: int) -> float:
    value = record.get(field)
    if value is None:
        raise PlanExpansionError(
            f"dataset {dataset_name!r} row {row}: field {field!r} is empty",
            details={"dataset": dataset_name, "row": row, "field": field},
        )
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise PlanExpansionError(
            f"dataset {dataset_name!r} row {row}: field {field!r} is not numeric ({value!r})",
            details={"dataset": dataset_name, "row": row, "field": field},
        ) from exc


def expand_plan(
    plan: DrawingPlan, datasets: dict[str, NormalizedDataset] | None = None,
    standards: dict | None = None,
) -> ExecutionProgram:
    datasets = datasets or {}
    primitives: list[PrimitiveOp] = []

    def emit(
        op_id: str,
        kind: str,
        layer: str | None,
        params: dict,
        row: int | None = None,
        derivation: dict | None = None,
    ) -> None:
        primitives.append(
            PrimitiveOp(
                id=f"{op_id}#{len(primitives) + 1:05d}",
                plan_operation_id=op_id,
                kind=kind,  # type: ignore[arg-type]
                layer=layer,
                params=params,
                source_row=row,
                derivation=derivation,
            )
        )

    def dataset_for(name: str, op_id: str) -> NormalizedDataset:
        dataset = datasets.get(name)
        if dataset is None:
            raise PlanExpansionError(
                f"operation {op_id} references unknown dataset {name!r}",
                details={"dataset": name, "available": sorted(datasets)},
            )
        return dataset

    for op in plan.operations:
        kind = op.type

        if kind == "create_layer":
            emit(op.id, "create_layer", None,
                 {"name": op.name, "color": op.color, "linetype": op.linetype})

        elif kind == "draw_line":
            emit(op.id, "draw_line", op.layer, {"start": op.start[:2], "end": op.end[:2]})

        elif kind == "add_leader":
            emit(op.id, "add_leader", op.layer, {"points": [p[:2] for p in op.points]})

        elif kind == "draw_polyline":
            points = [p[:2] for p in op.points]
            if op.closed and len(points) > 2 and points[0] == points[-1]:
                points.pop()
            params = {"points": points, "closed": op.closed}
            if op.bulges is not None:
                params["bulges"] = op.bulges
            emit(op.id, "draw_polyline", op.layer,
                 params)

        elif kind == "draw_rectangle":
            emit(op.id, "draw_rectangle", op.layer,
                 {"points": rectangle_from_corners(op.corner1, op.corner2), "closed": True})

        elif kind == "draw_circle":
            emit(op.id, "draw_circle", op.layer, {"center": op.center[:2], "radius": op.radius})

        elif kind == "draw_arc":
            emit(op.id, "draw_arc", op.layer,
                 {"center": op.center[:2], "radius": op.radius,
                  "start_angle": op.start_angle, "end_angle": op.end_angle})

        elif kind == "add_text":
            emit(op.id, "add_text", op.layer,
                 {"position": op.position[:2], "text": op.text, "height": op.height,
                  "rotation": op.rotation, "justify": op.justify})

        elif kind == "add_dimension":
            emit(op.id, "add_dimension", op.layer,
                 {"kind": op.kind, "start": op.start[:2], "end": op.end[:2],
                  "dim_line": op.dim_line[:2], "text_height": op.text_height})

        # ---- data-driven ------------------------------------------------- #
        elif kind == "draw_rectangles_from_data":
            dataset = dataset_for(op.dataset, op.id)
            for record in dataset.records:
                row = int(record.get("source_row", 0))
                x = _num(record, op.x_field, op.dataset, row)
                y = _num(record, op.y_field, op.dataset, row)
                w = _num(record, op.width_field, op.dataset, row)
                h = _num(record, op.height_field, op.dataset, row)
                if w <= 0 or h <= 0:
                    raise PlanExpansionError(
                        f"dataset {op.dataset!r} row {row}: non-positive size {w}x{h}",
                        details={"dataset": op.dataset, "row": row},
                    )
                points = rectangle_vertices(
                    center=[x, y] if op.anchor == "center" else None,
                    corner=None if op.anchor == "center" else [x, y],
                    width=w, height=h, anchor=op.anchor,
                )
                emit(
                    op.id, "draw_rectangle", op.layer, {"points": points, "closed": True}, row,
                    derivation={
                        "dataset": op.dataset,
                        "source_file": dataset.source_file,
                        "sheet": dataset.sheet,
                        "source_row": row,
                        "fields": {
                            "x": op.x_field, "y": op.y_field,
                            "width": op.width_field, "height": op.height_field,
                        },
                        "values": {"x": x, "y": y, "width": w, "height": h},
                        #: The numbers as read from the dataset, before any
                        #: arithmetic. Verification compares these with the
                        #: source cells, so "Python read the client's number"
                        #: is checkable separately from "Python placed it".
                        "source_values": {
                            op.x_field: x, op.y_field: y,
                            op.width_field: w, op.height_field: h,
                        },
                        "method": f"rectangle_vertices(anchor={op.anchor})",
                    },
                )

        elif kind == "draw_circles_from_data":
            dataset = dataset_for(op.dataset, op.id)
            for record in dataset.records:
                row = int(record.get("source_row", 0))
                x = _num(record, op.x_field, op.dataset, row)
                y = _num(record, op.y_field, op.dataset, row)
                if op.radius_field:
                    radius = _num(record, op.radius_field, op.dataset, row)
                elif op.diameter_field:
                    radius = _num(record, op.diameter_field, op.dataset, row) / 2.0
                else:
                    radius = float(op.radius or 0.0)
                if radius <= 0:
                    raise PlanExpansionError(
                        f"dataset {op.dataset!r} row {row}: non-positive radius {radius}",
                        details={"dataset": op.dataset, "row": row},
                    )
                emit(
                    op.id, "draw_circle", op.layer, {"center": [x, y], "radius": radius}, row,
                    derivation={
                        "dataset": op.dataset,
                        "source_file": dataset.source_file,
                        "sheet": dataset.sheet,
                        "source_row": row,
                        "fields": {
                            "x": op.x_field, "y": op.y_field,
                            "radius": op.radius_field, "diameter": op.diameter_field,
                        },
                        "values": {"x": x, "y": y, "radius": radius},
                        "source_values": {
                            op.x_field: x, op.y_field: y,
                            **({op.radius_field: radius} if op.radius_field else {}),
                            **({op.diameter_field: radius * 2.0} if op.diameter_field else {}),
                        },
                        "method": (
                            "radius_field" if op.radius_field
                            else "diameter_field/2" if op.diameter_field
                            else "constant_radius"
                        ),
                    },
                )

        elif kind == "draw_grid_from_data":
            dataset = dataset_for(op.dataset, op.id)
            if not dataset.records:
                raise PlanExpansionError(f"dataset {op.dataset!r} has no grid coordinates")
            axis_values = {
                axis: [_num(record, field, op.dataset, int(record.get("source_row", 0)))
                       for record in dataset.records]
                for axis, field in (("x", op.x_field), ("y", op.y_field))
            }
            for axis in ("x", "y") if op.axis == "both" else (op.axis,):
                span = axis_values["y" if axis == "x" else "x"]
                low, high = min(span) - op.extension, max(span) + op.extension
                if low == high:
                    raise PlanExpansionError(
                        f"dataset {op.dataset!r}: grid at {axis} coordinates has no perpendicular span"
                    )
                for position in cluster_values(axis_values[axis], op.tolerance):
                    start, end = (([position, low], [position, high]) if axis == "x"
                                  else ([low, position], [high, position]))
                    emit(op.id, "draw_line", op.layer, {"start": start, "end": end},
                         derivation={"dataset": op.dataset, "source_file": dataset.source_file,
                                     "sheet": dataset.sheet, "axis": axis, "position": position,
                                     "fields": {"x": op.x_field, "y": op.y_field},
                                     "method": "distinct source coordinates and perpendicular source extent"})

        elif kind == "draw_lines_from_data":
            dataset = dataset_for(op.dataset, op.id)
            axes = ("x1", "y1", "x2", "y2")
            fields = {axis: name for axis in axes
                      if (name := getattr(op, f"{axis}_field")) is not None}
            constants = {axis: getattr(op, axis) for axis in axes if axis not in fields}
            for record in dataset.records:
                row = int(record.get("source_row", 0))
                values = {**constants, **{
                    axis: _num(record, name, op.dataset, row)
                    for axis, name in fields.items()
                }}
                x1, y1, x2, y2 = (values[axis] for axis in axes)
                if (x1, y1) == (x2, y2):
                    raise PlanExpansionError(
                        f"dataset {op.dataset!r} row {row}: line start and end are the "
                        f"same point ({x1}, {y1})",
                        details={"dataset": op.dataset, "row": row},
                    )
                emit(
                    op.id, "draw_line", op.layer,
                    {"start": [x1, y1], "end": [x2, y2]}, row,
                    derivation={
                        "dataset": op.dataset,
                        "source_file": dataset.source_file,
                        "sheet": dataset.sheet,
                        "source_row": row,
                        "fields": fields,
                        "values": values,
                        "source_values": {name: values[axis] for axis, name in fields.items()},
                        "method": ("record fields and constant ordinates" if constants
                                   else "endpoints read from the record"),
                    },
                )

        elif kind == "add_texts_from_data":
            dataset = dataset_for(op.dataset, op.id)
            for record in dataset.records:
                row = int(record.get("source_row", 0))
                x = _num(record, op.x_field, op.dataset, row) + op.dx
                y = _num(record, op.y_field, op.dataset, row) + op.dy
                text = record.get(op.text_field)
                if text is None or str(text).strip() == "":
                    raise PlanExpansionError(
                        f"dataset {op.dataset!r} row {row}: text field {op.text_field!r} is empty",
                        details={"dataset": op.dataset, "row": row},
                    )
                emit(
                    op.id, "add_text", op.layer,
                    {"position": [x, y], "text": str(text), "height": op.height,
                     "rotation": 0.0, "justify": op.justify}, row,
                    derivation={
                        "dataset": op.dataset,
                        "source_file": dataset.source_file,
                        "sheet": dataset.sheet,
                        "source_row": row,
                        "fields": {"x": op.x_field, "y": op.y_field, "text": op.text_field},
                        "values": {"x": x, "y": y, "text": str(text)},
                        "source_values": {
                            op.x_field: x - op.dx, op.y_field: y - op.dy,
                        },
                        "method": f"position + offset(dx={op.dx:g}, dy={op.dy:g})",
                    },
                )

        elif kind == "draw_table_from_data":
            dataset = dataset_for(op.dataset, op.id)
            records = dataset.records[: op.max_rows] if op.max_rows else dataset.records
            text_layer = op.layer_text or op.layer
            title_layer = op.layer_title or text_layer

            try:
                layout = layout_for_table(op, records, standards)
            except ValueError as exc:
                raise PlanExpansionError(
                    f"operation {op.id}: {exc}", details={"operation": op.id}
                ) from exc

            table_provenance = {
                "dataset": op.dataset,
                "source_file": dataset.source_file,
                "sheet": dataset.sheet,
                "method": "build_table_layout",
            }

            for x_start, x_end, y in layout.horizontal_lines:
                emit(op.id, "draw_line", op.layer,
                     {"start": [x_start, y], "end": [x_end, y]},
                     derivation={**table_provenance, "part": "horizontal_rule"})
            for x, y_start, y_end in layout.vertical_lines:
                emit(op.id, "draw_line", op.layer,
                     {"start": [x, y_start], "end": [x, y_end]},
                     derivation={**table_provenance, "part": "vertical_rule"})

            for placement in layout.texts:
                layer = title_layer if placement.kind in ("title", "subtitle") else text_layer
                height = (
                    (op.title_height or op.text_height * 1.6)
                    if placement.kind in ("title", "subtitle")
                    else op.text_height
                )
                if not placement.text:
                    # An empty source value draws nothing. It is recorded in the
                    # table integrity check rather than filled in with a guess.
                    continue
                emit(
                    op.id, "add_text", layer,
                    {
                        "position": [placement.x, placement.y],
                        "text": placement.text,
                        "height": height,
                        "rotation": 0.0,
                        "justify": placement.align,
                        "width_factor": placement.width_factor,
                    },
                    row=placement.source_row,
                    derivation={
                        **table_provenance,
                        "part": placement.kind,
                        "column_index": placement.column_index,
                        "row_index": placement.row_index,
                        "source_row": placement.source_row,
                        "field": placement.field,
                        "value": placement.text,
                        "overflows_column": placement.overflows,
                        "cell_bounds": placement.bounds,
                    },
                )

        elif kind == "draw_pile_cap_detail":
            from domain.pile_cap_detail import PileCapDetailInput, compile_pile_cap_detail
            from domain.validators.plan import validate_plan

            dataset = dataset_for(op.dataset, op.id)
            if len(dataset.records) != 1 or dataset.sheet != "pile-cap-detail/1":
                raise PlanExpansionError("Pile-cap detailing requires one prepared engineering input.")
            try:
                source = PileCapDetailInput.model_validate_json(dataset.records[0]["specification"])
                nested = plan.model_copy(update={
                    "operations": compile_pile_cap_detail(source),
                    "datasets": [],
                })
                validation = validate_plan(nested, {}, standards)
                if not validation.passed:
                    raise ValueError(validation.as_feedback())
            except (KeyError, TypeError, ValueError) as exc:
                raise PlanExpansionError(f"Invalid pile-cap input: {exc}") from exc
            for primitive in expand_plan(nested, {}, standards).primitives:
                emit(op.id, primitive.kind, primitive.layer, primitive.params, row=1,
                     derivation={"dataset": op.dataset, "source_file": dataset.source_file,
                                 "source_row": 1, "component": primitive.plan_operation_id})

        else:  # pragma: no cover - the discriminated union makes this unreachable
            raise PlanExpansionError(f"no expansion rule for operation type {kind!r}")

    return ExecutionProgram(
        job_id=plan.job_id,
        plan_hash=plan.plan_hash(),
        units=plan.units,
        primitives=primitives,
    )
