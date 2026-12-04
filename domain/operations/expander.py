"""Plan -> execution program.

Every operation becomes one or more primitives with explicit numbers. This is
the step that guarantees drawing accuracy: a ``*_from_data`` operation is
unrolled here, in Python, reading the client's own values out of the normalised
dataset. The model never supplies those coordinates and never does the
arithmetic.
"""

from __future__ import annotations

import math

from domain.exceptions import PlanExpansionError
from domain.geometry import (
    cluster_values,
    point_on_circle,
    points_along_path,
    polar_array_angles,
    polygon_area,
    polygon_vertices,
    rectangle_from_corners,
    rectangle_vertices,
    rectangular_array_offsets,
    rotate_point,
)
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


def _placements(placement) -> list[tuple[list[float], float, float, dict]]:
    """How every copy in an array is positioned and oriented.

    Returned as (offset, place_angle, item_angle, derivation).

    ``place_angle`` moves the copy to its position and ``item_angle`` turns the
    copy about that position. They are deliberately separate: a polar array
    always distributes its copies about the centre, and ``rotate_items`` decides
    only whether each copy's own orientation follows the sweep.
    """
    kind = placement.pattern
    if kind == "rectangular":
        offsets = rectangular_array_offsets(
            placement.rows, placement.columns,
            placement.row_spacing, placement.column_spacing,
        )
        return [
            (offset, 0.0, 0.0, {
                "pattern": "rectangular",
                "index": index,
                "row": index // placement.columns,
                "column": index % placement.columns,
                "row_spacing": placement.row_spacing,
                "column_spacing": placement.column_spacing,
            })
            for index, offset in enumerate(offsets)
        ]

    if kind == "polar":
        angles = polar_array_angles(placement.count, placement.fill_angle)
        return [
            ([0.0, 0.0], angle, angle if placement.rotate_items else 0.0, {
                "pattern": "polar",
                "index": index,
                "center": list(placement.center[:2]),
                "angle": angle,
                "fill_angle": placement.fill_angle,
                "rotate_items": placement.rotate_items,
            })
            for index, angle in enumerate(angles)
        ]

    positions = points_along_path(
        [p[:2] for p in placement.points], placement.count, placement.include_ends
    )
    first = positions[0]
    return [
        ([position[0] - first[0], position[1] - first[1]], 0.0, 0.0, {
            "pattern": "path",
            "index": index,
            "position": position,
            "include_ends": placement.include_ends,
        })
        for index, position in enumerate(positions)
    ]


def _place(point, offset, place_angle: float, origin) -> list[float]:
    """Move a shape point into one array placement.

    A polar placement rotates about the array centre; the other patterns
    translate. Doing both in one place keeps every copy of a shape consistent,
    including the text and block insertions that carry their own rotation.
    """
    moved = [float(point[0]) + offset[0], float(point[1]) + offset[1]]
    if place_angle:
        moved = rotate_point(moved, origin, place_angle)
    return moved



#: Primitive kinds whose outline can serve as a hatch island.
_ISLAND_KINDS = frozenset({"draw_circle", "draw_rectangle", "draw_polygon", "draw_polyline"})


def _island_outlines(hatch, primitives) -> list[list[list[float]]]:
    """Closed outlines of the operations a hatch names as its voids."""
    if not hatch.island_operations:
        return []
    import math as _math

    wanted = list(dict.fromkeys(hatch.island_operations))
    by_operation: dict[str, list] = {}
    for primitive in primitives:
        if primitive.plan_operation_id in wanted and primitive.kind in _ISLAND_KINDS:
            by_operation.setdefault(primitive.plan_operation_id, []).append(primitive)

    outlines: list[list[list[float]]] = []
    for operation_id in wanted:
        if operation_id == hatch.id:
            raise PlanExpansionError(
                f"operation {hatch.id}: a hatch cannot be its own island",
                details={"operation": hatch.id},
            )
        found = by_operation.get(operation_id)
        if not found:
            raise PlanExpansionError(
                f"operation {hatch.id}: island_operations names {operation_id!r}, which "
                "draws no closed outline before this hatch. Name an operation that "
                "draws a circle, rectangle, polygon or closed polyline, and place it "
                "earlier in the plan.",
                details={"operation": hatch.id, "island_operation": operation_id},
            )
        for primitive in found:
            params = primitive.params or {}
            if primitive.kind == "draw_circle":
                centre, radius = params.get("center"), float(params.get("radius") or 0)
                if radius <= 0:
                    continue
                # A hatch boundary is a polygon, so a circular void is taken
                # round at a fixed resolution. Verification compares the area
                # this produces, not the ideal circle.
                outlines.append([
                    [centre[0] + radius * _math.cos(2 * _math.pi * i / 32),
                     centre[1] + radius * _math.sin(2 * _math.pi * i / 32)]
                    for i in range(32)
                ])
            elif params.get("closed") and len(params.get("points") or []) >= 3:
                outlines.append([[float(p[0]), float(p[1])] for p in params["points"]])
    return outlines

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

        elif kind == "draw_ellipse":
            half = op.major_axis_length / 2.0
            major = [
                half * math.cos(math.radians(op.rotation)),
                half * math.sin(math.radians(op.rotation)),
            ]
            emit(op.id, "draw_ellipse", op.layer,
                 {"center": op.center[:2], "major_axis": major,
                  "ratio": op.minor_axis_length / op.major_axis_length,
                  "start_param": op.start_param, "end_param": op.end_param},
                 derivation={
                     "method": "major/minor axis lengths and rotation to a DXF major vector",
                     "major_axis_length": op.major_axis_length,
                     "minor_axis_length": op.minor_axis_length,
                     "rotation": op.rotation,
                 })

        elif kind == "draw_polygon":
            try:
                points = polygon_vertices(
                    op.center, op.radius, op.sides, op.rotation, op.radius_measures
                )
            except ValueError as exc:
                raise PlanExpansionError(f"operation {op.id}: {exc}") from exc
            emit(op.id, "draw_polyline", op.layer, {"points": points, "closed": True},
                 derivation={
                     "method": f"regular polygon, radius measured {op.radius_measures}",
                     "sides": op.sides, "radius": op.radius, "rotation": op.rotation,
                     # Both across-size recordings, so the drawn polygon can be
                     # checked against whichever one the source stated.
                     "across_flats": (
                         2.0 * op.radius if op.radius_measures == "to_edge"
                         else 2.0 * op.radius * math.cos(math.pi / op.sides)
                     ),
                     "across_corners": (
                         2.0 * op.radius if op.radius_measures == "to_vertex"
                         else 2.0 * op.radius / math.cos(math.pi / op.sides)
                     ),
                 })

        elif kind == "add_mtext":
            # MTEXT marks a paragraph break with \P, so a note written with
            # newlines arrives as the paragraphs the user typed.
            emit(op.id, "add_mtext", op.layer,
                 {"position": op.position[:2],
                  "text": op.text.replace("\r\n", "\n").replace("\n", "\\P"),
                  "height": op.height, "width": op.width,
                  "attachment": op.attachment, "rotation": op.rotation},
                 derivation={"method": "newlines converted to MTEXT paragraph breaks",
                             "lines": len(op.text.splitlines()) or 1})

        elif kind == "add_hatch":
            points = [p[:2] for p in op.points]
            islands = [[p[:2] for p in island] for island in op.islands]
            # Outlines of operations named as voids. They are already expanded,
            # so an array's generated positions are available here even though
            # the planner never saw them.
            resolved = _island_outlines(op, primitives)
            islands.extend(resolved)
            try:
                area = polygon_area(points) - sum(polygon_area(i) for i in islands)
            except ValueError as exc:
                raise PlanExpansionError(f"operation {op.id}: {exc}") from exc
            if area <= 0:
                raise PlanExpansionError(
                    f"operation {op.id}: the islands cover the whole hatch boundary",
                    details={"operation": op.id},
                )
            # An island reaching outside the boundary is a planning mistake. Its
            # area would be subtracted in full while AutoCAD clips it, so the
            # predicted area would be wrong and verification would fail with a
            # number instead of a reason.
            from domain.validators.hatch_voids import point_in_polygon as _inside
            for index, island in enumerate(islands):
                outside = [v for v in island if not _inside(v, points)]
                if outside:
                    raise PlanExpansionError(
                        f"operation {op.id}: island {index} is not inside the hatch "
                        f"boundary ({len(outside)} of {len(island)} vertices fall "
                        "outside). An island must be a void within the filled "
                        "region; check the boundary or the feature position.",
                        details={"operation": op.id, "island": index},
                    )
            emit(op.id, "add_hatch", op.layer,
                 {"points": points, "islands": islands, "pattern": op.pattern,
                  "scale": op.scale, "angle": op.angle},
                 derivation={
                     "method": "shoelace boundary area less island areas",
                     # Verification compares this with the area AutoCAD reports
                     # for the hatch, which is what proves the boundary closed.
                     "expected_area": area,
                     "islands": len(islands),
                     "islands_from_operations": len(resolved),
                     "island_operations": list(op.island_operations),
                 })

        elif kind == "add_radial_dimension":
            chord = point_on_circle(op.center, op.radius, op.angle)
            far_chord = point_on_circle(op.center, op.radius, op.angle + 180.0)
            emit(op.id, "add_radial_dimension", op.layer,
                 {"kind": op.kind, "center": op.center[:2], "chord": chord,
                  "far_chord": far_chord,
                  "leader_length": op.leader_length, "text_height": op.text_height},
                 derivation={
                     "method": "exact point on the circle at the requested angle",
                     "radius": op.radius, "angle": op.angle,
                     "expected_measurement": (
                         op.radius if op.kind == "radius" else op.radius * 2.0
                     ),
                 })

        elif kind == "add_angular_dimension":
            first = math.atan2(op.point_1[1] - op.vertex[1], op.point_1[0] - op.vertex[0])
            second = math.atan2(op.point_2[1] - op.vertex[1], op.point_2[0] - op.vertex[0])
            included = math.degrees((second - first) % (2.0 * math.pi))
            emit(op.id, "add_angular_dimension", op.layer,
                 {"vertex": op.vertex[:2], "point_1": op.point_1[:2],
                  "point_2": op.point_2[:2], "text_point": op.text_point[:2],
                  "text_height": op.text_height},
                 derivation={"method": "included angle of the two legs at the vertex",
                             "expected_measurement": included})

        elif kind == "add_ordinate_dimension":
            emit(op.id, "add_ordinate_dimension", op.layer,
                 {"axis": op.axis, "feature": op.feature[:2],
                  "leader": op.leader[:2], "text_height": op.text_height},
                 derivation={"method": f"{op.axis} ordinate of the feature point",
                             "expected_measurement": float(
                                 op.feature[0] if op.axis == "x" else op.feature[1]
                             )})

        elif kind == "define_block":
            items = []
            for item in op.items:
                if item.item == "line":
                    items.append(["line", item.start[:2], item.end[:2]])
                elif item.item == "circle":
                    items.append(["circle", item.center[:2], item.radius])
                elif item.item == "arc":
                    items.append(["arc", item.center[:2], item.radius,
                                  item.start_angle, item.end_angle])
                elif item.item == "polyline":
                    items.append(["polyline", item.closed] + [p[:2] for p in item.points])
                elif item.item == "text":
                    items.append(["text", item.position[:2], item.text,
                                  item.height, item.rotation])
                else:
                    items.append(["attribute", item.position[:2], item.prompt or item.tag,
                                  item.tag.upper(), item.default or item.tag.upper(),
                                  item.height])
            emit(op.id, "define_block", None, {"name": op.name, "items": items},
                 derivation={"method": "block table record built from explicit items",
                             "items": len(items),
                             "attribute_tags": sorted(
                                 i.tag.upper() for i in op.items if i.item == "attribute"
                             )})

        elif kind == "insert_block":
            emit(op.id, "insert_block", op.layer,
                 {"name": op.name, "position": op.position[:2],
                  "x_scale": op.x_scale, "y_scale": op.y_scale, "rotation": op.rotation,
                  "attributes": [[a.tag.upper(), a.value] for a in op.attributes]})

        elif kind == "insert_blocks_from_data":
            dataset = dataset_for(op.dataset, op.id)
            for record in dataset.records:
                row = int(record.get("source_row", 0))
                x = _num(record, op.x_field, op.dataset, row) + op.dx
                y = _num(record, op.y_field, op.dataset, row) + op.dy
                rotation = (
                    _num(record, op.rotation_field, op.dataset, row)
                    if op.rotation_field else op.rotation
                )
                attributes = []
                for tag, field in op.attribute_fields.items():
                    value = record.get(field)
                    if value is None or str(value).strip() == "":
                        raise PlanExpansionError(
                            f"dataset {op.dataset!r} row {row}: field {field!r} for "
                            f"block attribute {tag!r} is empty",
                            details={"dataset": op.dataset, "row": row, "field": field},
                        )
                    attributes.append([tag.upper(), str(value)])
                emit(
                    op.id, "insert_block", op.layer,
                    {"name": op.name, "position": [x, y], "x_scale": op.scale,
                     "y_scale": op.scale, "rotation": rotation, "attributes": attributes},
                    row,
                    derivation={
                        "dataset": op.dataset,
                        "source_file": dataset.source_file,
                        "sheet": dataset.sheet,
                        "source_row": row,
                        "fields": {"x": op.x_field, "y": op.y_field,
                                   **{f"attribute:{tag}": field
                                      for tag, field in op.attribute_fields.items()}},
                        "values": {"x": x, "y": y, "rotation": rotation},
                        "source_values": {op.x_field: x - op.dx, op.y_field: y - op.dy},
                        "method": f"block insertion + offset(dx={op.dx:g}, dy={op.dy:g})",
                    },
                )

        elif kind == "array_pattern":
            shape = op.shape
            try:
                placements = _placements(op.placement)
            except ValueError as exc:
                raise PlanExpansionError(f"operation {op.id}: {exc}") from exc
            origin = (op.placement.center[:2]
                      if op.placement.pattern == "polar" else [0.0, 0.0])
            # Where the shape starts, for a polar array. A stated first-bolt
            # angle is a bearing from the array centre, and the sweep offsets
            # alone cannot express it.
            start_bearing = None
            if op.placement.pattern == "polar":
                anchor = getattr(shape, "center", None) or getattr(shape, "position", None)
                if anchor is not None:
                    start_bearing = math.degrees(math.atan2(
                        anchor[1] - origin[1], anchor[0] - origin[0]
                    )) % 360.0

            drawn: dict[str, int] = {}
            for offset, place_angle, item_angle, origin_note in placements:
                provenance = {
                    "method": "array placement computed in Python",
                    "shape": shape.shape,
                    "placement": origin_note,
                    "offset": offset,
                    "place_angle": place_angle,
                    "item_angle": item_angle,
                }
                if start_bearing is not None:
                    provenance["start_bearing"] = round(start_bearing, 9)
                    provenance["bearing"] = round((start_bearing + place_angle) % 360.0, 9)
                if shape.shape == "polyline":
                    params = {
                        "points": [_place(p, offset, place_angle, origin)
                                   for p in shape.points],
                        "closed": shape.closed,
                    }
                    if shape.bulges is not None:
                        params["bulges"] = shape.bulges
                    key = repr(params["points"])
                    emit(op.id, "draw_polyline", op.layer, params, derivation=provenance)
                elif shape.shape == "circle":
                    center = _place(shape.center, offset, place_angle, origin)
                    key = repr(center)
                    emit(op.id, "draw_circle", op.layer,
                         {"center": center, "radius": shape.radius},
                         derivation=provenance)
                elif shape.shape == "text":
                    position = _place(shape.position, offset, place_angle, origin)
                    key = repr((position, item_angle))
                    emit(op.id, "add_text", op.layer,
                         {"position": position, "text": shape.text,
                          "height": shape.height, "rotation": item_angle,
                          "justify": shape.justify},
                         derivation=provenance)
                else:
                    position = _place(shape.position, offset, place_angle, origin)
                    key = repr((position, item_angle))
                    emit(op.id, "insert_block", op.layer,
                         {"name": shape.name, "position": position,
                          "x_scale": shape.scale, "y_scale": shape.scale,
                          "rotation": item_angle, "attributes": []},
                         derivation=provenance)
                drawn[key] = drawn.get(key, 0) + 1
            # Eight bolt holes drawn on top of each other read back as eight
            # correct circles, because nothing compared them with each other.
            # An array that collapses is a geometry error, not a presentation
            # one, so it stops the plan here.
            repeated = sorted(k for k, count in drawn.items() if count > 1)
            if repeated:
                raise PlanExpansionError(
                    f"operation {op.id}: the array places "
                    f"{sum(drawn[k] for k in repeated)} copies at "
                    f"{len(repeated)} position(s) that already hold a copy. "
                    "Check the spacing, the count and the sweep.",
                    details={"operation": op.id, "duplicate_placements": len(repeated)},
                )

        elif kind == "draw_pile_cap_detail":
            from domain.pile_cap_detail import PileCapDetailInput, compile_pile_cap_detail
            from domain.validators.plan import validate_plan

            dataset = dataset_for(op.dataset, op.id)
            if len(dataset.records) != 1 or dataset.sheet not in ("pile-cap-detail/1", "pile-cap-view/1"):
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
