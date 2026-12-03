"""Post-execution verification.

A job is not successful because AutoCAD returned without an exception. Every
entity AutoCAD created is read back out of the drawing database by the
AutoLISP library and compared here against the primitive that asked for it:
entity type, layer, and the actual geometry.
"""

from __future__ import annotations

import math
from typing import Any

from domain.models import (
    EXPECTED_ENTITY_TYPE,
    ExecutionProgram,
    OperationResult,
    VerificationReport,
)
from infrastructure.logging.setup import get_logger

log = get_logger("autocad.verifier")

#: AutoCAD stores doubles; a micron is far below any drawing tolerance.
TOLERANCE = 1e-3


def _close(a: float, b: float, tolerance: float = TOLERANCE) -> bool:
    return abs(float(a) - float(b)) <= tolerance


def _points_close(expected, actual, tolerance: float = TOLERANCE) -> bool:
    if actual is None or expected is None:
        return False
    return _close(expected[0], actual[0], tolerance) and _close(expected[1], actual[1], tolerance)


#: MTEXT attachment point names and their DXF group 71 codes.
ATTACHMENT_CODES = {
    "top_left": 1, "top_center": 2, "top_right": 3,
    "middle_left": 4, "middle_center": 5, "middle_right": 6,
    "bottom_left": 7, "bottom_center": 8, "bottom_right": 9,
}


def _compare_geometry(
    kind: str, params: dict, geometry: dict, tolerance: float = TOLERANCE,
    derivation: dict | None = None,
) -> list[str]:
    """Return a list of human-readable differences, empty when it matches.

    ``derivation`` carries the value Python predicted for readbacks that report
    a measurement rather than the input geometry -- a hatch area, a dimension's
    measured value. Those are the only evidence AutoCAD offers that the
    operation did what was asked, so they are compared rather than skipped.
    """
    problems: list[str] = []
    # Named apart from the per-branch locals below, which reuse 'expected'.
    predicted = derivation or {}

    if kind == "draw_line":
        if not _points_close(params["start"], geometry.get("start"), tolerance):
            problems.append(f"start {params['start']} != {geometry.get('start')}")
        if not _points_close(params["end"], geometry.get("end"), tolerance):
            problems.append(f"end {params['end']} != {geometry.get('end')}")

    elif kind in ("draw_polyline", "draw_rectangle", "add_leader"):
        expected = params.get("points", [])
        actual = geometry.get("points", []) or []
        if len(expected) != len(actual):
            problems.append(f"{len(expected)} vertices requested, {len(actual)} created")
        else:
            for index, (e, a) in enumerate(zip(expected, actual)):
                if not _points_close(e, a, tolerance):
                    problems.append(f"vertex {index} {e} != {a}")
        if params.get("closed") and geometry.get("closed") is False:
            problems.append("polyline should be closed but is open")
        if "bulges" in params:
            actual_bulges = geometry.get("bulges") or []
            if len(actual_bulges) != len(params["bulges"]) or any(
                not _close(wanted, observed, 1e-7)
                for wanted, observed in zip(params["bulges"], actual_bulges)
            ):
                problems.append("polyline segment bulges differ")

    elif kind == "draw_circle":
        if not _points_close(params["center"], geometry.get("center"), tolerance):
            problems.append(f"centre {params['center']} != {geometry.get('center')}")
        if not _close(params["radius"], geometry.get("radius", -1), tolerance):
            problems.append(f"radius {params['radius']} != {geometry.get('radius')}")

    elif kind == "draw_arc":
        if not _points_close(params["center"], geometry.get("center"), tolerance):
            problems.append(f"centre {params['center']} != {geometry.get('center')}")
        if not _close(params["radius"], geometry.get("radius", -1), tolerance):
            problems.append(f"radius {params['radius']} != {geometry.get('radius')}")
        for key in ("start_angle", "end_angle"):
            expected = float(params[key]) % 360.0
            actual = float(geometry.get(key, -999)) % 360.0
            if not _close(expected, actual, 1e-6) and not _close(
                abs(expected - actual), 360.0, 1e-6
            ):
                problems.append(f"{key} {params[key]} != {geometry.get(key)}")

    elif kind == "add_text":
        if not _points_close(params["position"], geometry.get("position"), tolerance):
            problems.append(f"position {params['position']} != {geometry.get('position')}")
        if str(params["text"]) != str(geometry.get("text")):
            problems.append(f"text {params['text']!r} != {geometry.get('text')!r}")
        if not _close(params["height"], geometry.get("height", -1), tolerance):
            problems.append(f"height {params['height']} != {geometry.get('height')}")
        if "horizontal_justification" in geometry:
            expected_justify = {"left": 0, "center": 1, "right": 2}[params.get("justify", "center")]
            if (geometry["horizontal_justification"] != expected_justify
                    or geometry.get("vertical_justification") != 2):
                problems.append(f"text justification differs from middle/{params.get('justify')}")
        if "width_factor" in params and not _close(
            params["width_factor"], geometry.get("width_factor", -1), tolerance
        ):
            problems.append(f"text width factor differs from {params['width_factor']}")

    elif kind == "add_dimension":
        # The extension line origins are what the dimension actually measures
        # between, and they are exact at creation. The DXF measured value (42)
        # is only filled in on regen, so it is used as a cross-check when
        # present and never as the primary evidence.
        wanted = math.dist(params["start"][:2], params["end"][:2])
        first, second = geometry.get("extension_1"), geometry.get("extension_2")
        if first and second:
            if not _points_close(params["start"], first, max(tolerance, 1e-6)):
                problems.append(f"first extension point {params['start']} != {first}")
            if not _points_close(params["end"], second, max(tolerance, 1e-6)):
                problems.append(f"second extension point {params['end']} != {second}")
            spanned = math.dist(first[:2], second[:2])
            if not _close(wanted, spanned, 0.01):
                problems.append(f"dimension spans {spanned:.3f}, expected {wanted:.3f}")
        else:
            measured = geometry.get("measurement")
            if not measured:
                problems.append(
                    "dimension reported neither extension points nor a measurement"
                )
            elif not _close(wanted, measured, 0.01):
                problems.append(f"measurement {measured} != distance {wanted:.3f}")

    elif kind == "draw_ellipse":
        if not _points_close(params["center"], geometry.get("center"), tolerance):
            problems.append(f"centre {params['center']} != {geometry.get('center')}")
        if not _points_close(params["major_axis"], geometry.get("major_axis"), tolerance):
            problems.append(
                f"major axis {params['major_axis']} != {geometry.get('major_axis')}")
        if not _close(params["ratio"], geometry.get("ratio", -1), 1e-6):
            problems.append(f"axis ratio {params['ratio']} != {geometry.get('ratio')}")
        for key in ("start_param", "end_param"):
            wanted = float(params[key]) % 360.0
            actual = float(geometry.get(key, -999)) % 360.0
            if not _close(wanted, actual, 1e-6) and not _close(
                abs(wanted - actual), 360.0, 1e-6
            ):
                problems.append(f"{key} {params[key]} != {geometry.get(key)}")

    elif kind == "add_mtext":
        if not _points_close(params["position"], geometry.get("position"), tolerance):
            problems.append(f"position {params['position']} != {geometry.get('position')}")
        # AutoCAD stores the formatting codes it was given, so the comparison is
        # on the stored string. A note that lost a paragraph break, or was
        # truncated at a group-3 chunk boundary, differs here.
        if str(params["text"]) != str(geometry.get("text")):
            problems.append(f"mtext {params['text']!r} != {geometry.get('text')!r}")
        if not _close(params["height"], geometry.get("height", -1), tolerance):
            problems.append(f"height {params['height']} != {geometry.get('height')}")
        if not _close(params["width"], geometry.get("width", -1), tolerance):
            problems.append(f"wrapping width {params['width']} != {geometry.get('width')}")
        wanted_attachment = ATTACHMENT_CODES[params.get("attachment", "top_left")]
        if geometry.get("attachment") is not None and (
            int(geometry["attachment"]) != wanted_attachment
        ):
            problems.append(
                f"attachment {params.get('attachment')} != code {geometry.get('attachment')}")

    elif kind == "add_hatch":
        if str(params["pattern"]).upper() != str(geometry.get("pattern", "")).upper():
            problems.append(f"pattern {params['pattern']!r} != {geometry.get('pattern')!r}")
        if geometry.get("loops") is not None and int(geometry["loops"]) != 1 + len(
            params.get("islands") or []
        ):
            problems.append(
                f"{1 + len(params.get('islands') or [])} boundary loop(s) requested, "
                f"{geometry.get('loops')} created")
        if str(params["pattern"]).upper() != "SOLID":
            if not _close(params["scale"], geometry.get("scale", -1), 1e-6):
                problems.append(f"pattern scale {params['scale']} != {geometry.get('scale')}")
            wanted_angle = float(params.get("angle", 0.0)) % 360.0
            actual_angle = float(geometry.get("angle", -999)) % 360.0
            if not _close(wanted_angle, actual_angle, 1e-4):
                problems.append(f"pattern angle {params.get('angle')} != {geometry.get('angle')}")
        # The filled area is what proves the boundary closed and the islands
        # were subtracted. A relative tolerance keeps it meaningful for a
        # section fill of any size.
        if "expected_area" in predicted:
            wanted_area = float(predicted["expected_area"])
            actual_area = geometry.get("area")
            if actual_area is None:
                problems.append("hatch reported no area")
            elif not _close(wanted_area, float(actual_area), max(tolerance, wanted_area * 1e-6)):
                problems.append(
                    f"filled area {float(actual_area):.4f} != boundary area {wanted_area:.4f}")

    elif kind in (
        "add_radial_dimension", "add_angular_dimension", "add_ordinate_dimension"
    ):
        if params.get("kind") and geometry.get("kind") and not str(
            geometry["kind"]
        ).startswith(str(params["kind"])):
            problems.append(f"dimension kind {params['kind']!r} != {geometry['kind']!r}")
        if "expected_measurement" in predicted:
            wanted_measure = float(predicted["expected_measurement"])
            measured = geometry.get("measurement")
            if measured is None:
                problems.append("dimension reported no measurement")
            elif not _close(wanted_measure, float(measured), max(0.001, abs(wanted_measure) * 1e-6)):
                problems.append(
                    f"dimension measures {float(measured):.6f}, expected {wanted_measure:.6f}")

    elif kind == "insert_block":
        if str(params["name"]).upper() != str(geometry.get("name", "")).upper():
            problems.append(f"block {params['name']!r} != {geometry.get('name')!r}")
        if not _points_close(params["position"], geometry.get("position"), tolerance):
            problems.append(f"position {params['position']} != {geometry.get('position')}")
        for key in ("x_scale", "y_scale"):
            if not _close(params[key], geometry.get(key, -1), 1e-9):
                problems.append(f"{key} {params[key]} != {geometry.get(key)}")
        wanted_rotation = float(params.get("rotation", 0.0)) % 360.0
        actual_rotation = float(geometry.get("rotation", -999)) % 360.0
        if not _close(wanted_rotation, actual_rotation, 1e-6):
            problems.append(f"rotation {params.get('rotation')} != {geometry.get('rotation')}")
        # An attribute that silently failed to take its value would leave an
        # unlabelled symbol, so every requested tag is checked by value.
        placed = {
            str(a.get("tag", "")).upper(): str(a.get("value", ""))
            for a in (geometry.get("attributes") or [])
        }
        for tag, value in params.get("attributes") or []:
            if placed.get(str(tag).upper()) != str(value):
                problems.append(
                    f"attribute {tag} is {placed.get(str(tag).upper())!r}, expected {value!r}")

    return problems


def verify(
    program: ExecutionProgram,
    results: list[OperationResult],
    reported: dict[str, Any],
    tolerance: float = TOLERANCE,
    method: str = "autocad_readback",
) -> VerificationReport:
    by_id = {r.operation_id: r for r in results}
    expected_layers = program.expected_layer_counts()
    actual_layers = {str(k): int(v) for k, v in (reported.get("layers") or {}).items()}

    type_mismatches: list[dict[str, str]] = []
    geometry_mismatches: list[dict[str, Any]] = []
    missing: list[str] = []
    checked = 0

    for primitive in program.primitives:
        result = by_id.get(primitive.id)
        if result is None:
            missing.append(primitive.id)
            continue
        if result.status != "success":
            continue

        wanted_type = EXPECTED_ENTITY_TYPE.get(primitive.kind)
        if wanted_type is None:
            continue

        if len(result.entities) != 1:
            type_mismatches.append(
                {
                    "operation_id": primitive.id,
                    "problem": f"expected 1 entity, got {len(result.entities)}",
                }
            )
            continue

        entity = result.entities[0]
        if entity.entity_type != wanted_type:
            type_mismatches.append(
                {
                    "operation_id": primitive.id,
                    "problem": f"expected {wanted_type}, got {entity.entity_type}",
                }
            )
        if primitive.layer and entity.layer != primitive.layer:
            type_mismatches.append(
                {
                    "operation_id": primitive.id,
                    "problem": f"expected layer {primitive.layer}, got {entity.layer}",
                }
            )

        problems = _compare_geometry(
            primitive.kind, primitive.params, entity.geometry, tolerance,
            primitive.derivation,
        )
        bounds = (primitive.derivation or {}).get("cell_bounds")
        if bounds and method == "autocad_readback":
            lo = entity.geometry.get("bounds_min")
            hi = entity.geometry.get("bounds_max")
            if (entity.geometry.get("horizontal_justification") is None
                    or lo is None or hi is None or lo[0] < bounds[0] - tolerance
                    or lo[1] < bounds[1] - tolerance or hi[0] > bounds[2] + tolerance
                    or hi[1] > bounds[3] + tolerance):
                problems.append(f"text bounds {lo} to {hi} exceed cell {bounds}")
        checked += 1
        if problems:
            geometry_mismatches.append(
                {
                    "operation_id": primitive.id,
                    "plan_operation_id": primitive.plan_operation_id,
                    "kind": primitive.kind,
                    "handle": entity.handle,
                    "problems": problems[:5],
                }
            )

    layer_mismatches = {
        layer: {"expected": count, "actual": actual_layers.get(layer, 0)}
        for layer, count in expected_layers.items()
        if actual_layers.get(layer, 0) != count
    }

    report = VerificationReport(
        passed=not (layer_mismatches or type_mismatches or geometry_mismatches or missing),
        entity_count_actual=int(reported.get("entity_count") or 0),
        entity_count_expected=program.expected_entities,
        expected_layer_counts=expected_layers,
        actual_layer_counts=actual_layers,
        layer_mismatches=layer_mismatches,
        type_mismatches=type_mismatches[:50],
        geometry_mismatches=geometry_mismatches[:50],
        operations_without_result=missing[:50],
        geometry_checked=checked,
        tolerance_mm=tolerance,
        method=method,  # type: ignore[arg-type]
    )
    log.info(
        "verification %s: %d entities checked against the plan",
        "passed" if report.passed else "FAILED",
        checked,
    )
    return report


def compare_saved_model_space(program, execution, native, tolerance=TOLERANCE) -> dict:
    """Compare persisted COM geometry to the approved primitives after reopening."""
    actual = {entity["handle"]: entity for entity in native["model_space"]}
    created = {result.operation_id: result for result in execution.results}
    checked = 0
    issues = []
    seen = set()
    for primitive in program.primitives:
        wanted_type = EXPECTED_ENTITY_TYPE.get(primitive.kind)
        if wanted_type is None:
            continue
        result = created.get(primitive.id)
        if result is None or len(result.entities) != 1:
            issues.append(f"{primitive.id}: missing execution result")
            continue
        handle = result.entities[0].handle
        entity = actual.get(handle)
        if entity is None or handle in seen:
            issues.append(f"{primitive.id}: missing or duplicate handle {handle}")
            continue
        seen.add(handle)
        object_name = entity["type"]
        native_type = {
            "AcDbLine": "LINE", "AcDbPolyline": "LWPOLYLINE", "AcDbCircle": "CIRCLE",
            "AcDbArc": "ARC", "AcDbText": "TEXT", "AcDbLeader": "LEADER",
            "AcDbEllipse": "ELLIPSE", "AcDbMText": "MTEXT", "AcDbHatch": "HATCH",
            "AcDbBlockReference": "INSERT",
        }.get(object_name, "DIMENSION" if object_name.endswith("Dimension") else object_name)
        if wanted_type != native_type or primitive.layer != entity["layer"]:
            issues.append(f"{primitive.id}: native type or layer differs")
            continue
        data = entity["geometry"]
        geometry = {
            "start": data.get("StartPoint"), "end": data.get("EndPoint"),
            "center": data.get("Center"), "closed": data.get("Closed"),
            "position": data.get("TextAlignmentPoint"), "text": data.get("TextString"),
            "measurement": data.get("Measurement"), "extension_1": data.get("ExtLine1Point"),
            "extension_2": data.get("ExtLine2Point"),
        }
        for name, key in (
            ("radius", "Radius"), ("height", "Height"), ("width_factor", "ScaleFactor"),
            ("major_axis", "MajorAxis"), ("ratio", "RadiusRatio"),
            ("width", "Width"), ("attachment", "AttachmentPoint"),
            ("pattern", "PatternName"), ("scale", "PatternScale"),
            ("area", "Area"), ("loops", "NumberOfLoops"),
            ("name", "Name"), ("x_scale", "XScaleFactor"), ("y_scale", "YScaleFactor"),
        ):
            if key in data:
                geometry[name] = data[key]
        if native_type == "MTEXT":
            geometry["position"] = data.get("InsertionPoint")
        if native_type in ("HATCH", "INSERT", "ELLIPSE"):
            # Rotation and the pattern angle are stored in radians; the plan and
            # the AutoLISP echo both speak degrees.
            for name, key in (("angle", "PatternAngle"), ("rotation", "Rotation")):
                if key in data:
                    geometry[name] = math.degrees(data[key])
        if native_type == "INSERT":
            geometry["position"] = data.get("InsertionPoint")
            geometry["attributes"] = [
                {"tag": item.get("tag"), "value": item.get("text")}
                for item in (data.get("Attributes") or [])
            ]
        for name, key in (
            ("start_param", "StartParameter"), ("end_param", "EndParameter"),
        ):
            if key in data:
                geometry[name] = math.degrees(data[key])
        for name, key in (("start_angle", "StartAngle"), ("end_angle", "EndAngle")):
            if key in data:
                geometry[name] = math.degrees(data[key])
        if primitive.kind == "add_angular_dimension" and geometry.get("measurement") is not None:
            # COM reports an angular measurement in radians. The plan and the
            # AutoLISP echo both speak degrees, so converting here keeps the two
            # verification stages comparing the same quantity.
            geometry["measurement"] = math.degrees(geometry["measurement"])
        coordinates = data.get("Coordinates", [])
        stride = 3 if native_type == "LEADER" else 2
        geometry["points"] = [coordinates[i:i + 2] for i in range(0, len(coordinates), stride)]
        geometry["bulges"] = data.get("Bulges")
        if native_type == "TEXT":
            alignment = data.get("Alignment", -1)
            geometry["horizontal_justification"] = alignment - 9
            geometry["vertical_justification"] = 2 if alignment in (9, 10, 11) else -1
        mismatches = _compare_geometry(
            primitive.kind, primitive.params, geometry, tolerance, primitive.derivation
        )
        bounds = (primitive.derivation or {}).get("cell_bounds")
        if bounds:
            box = data.get("BoundingBox")
            if (not box or box[0][0] < bounds[0] - tolerance or box[0][1] < bounds[1] - tolerance
                    or box[1][0] > bounds[2] + tolerance or box[1][1] > bounds[3] + tolerance):
                mismatches.append("saved text exceeds its cell or has no readable bounds")
        issues.extend(f"{primitive.id} ({handle}): {message}" for message in mismatches)
        checked += 1
    if len(seen) != len(native["model_space"]):
        issues.append("Unexpected model-space entities or duplicate native handles")
    units = {"in": 1, "ft": 2, "mm": 4, "cm": 5, "m": 6}
    if native["insunits"] != units.get(program.units):
        issues.append(f"Saved INSUNITS {native['insunits']} differs from {program.units}")
    return {"passed": not issues, "entities_checked": checked, "issues": issues}


def compare_saved_values_to_source(program, datasets, native, tolerance=TOLERANCE) -> dict:
    """Check the text saved in the DWG against the source cells behind it.

    ``compare_saved_model_space`` proves the drawing matches the approved
    program. It cannot prove the program said the right thing, because both
    sides of that comparison are derived from the same expansion. This check
    closes the loop from the other end: for every value a data-driven operation
    drew, it takes the untouched source cell recorded with the dataset and
    requires a text entity in the saved model space, at the expected point,
    carrying exactly that value.

    Entities are located by position rather than by handle, so this check does
    not depend on the execution report either.
    """
    from domain.tables import format_cell
    from domain.validators.invariants import displayed_field

    texts = [entity for entity in native["model_space"] if entity["type"] == "AcDbText"]
    scales = {name: dataset.scales for name, dataset in datasets.items()}
    raw = {name: dataset.raw_by_source_row for name, dataset in datasets.items()}

    # How many displayed source values this program is supposed to have put in
    # the drawing. Counting it separately is what stops the check reporting
    # success after silently matching nothing.
    expected_total = sum(
        1 for primitive in program.primitives
        if primitive.kind == "add_text"
        and (primitive.derivation or {}).get("dataset")
        and displayed_field(primitive.derivation or {})
        and (primitive.derivation or {}).get("source_row") is not None
    )

    checked = 0
    issues: list[str] = []
    matched: list[dict] = []
    for primitive in program.primitives:
        origin = primitive.derivation or {}
        # A table cell records its field directly; add_texts_from_data records
        # it under the "text" role. Reading only the former checked nothing at
        # all for a data-driven label and reported a confident zero.
        dataset_name, field = origin.get("dataset"), displayed_field(origin)
        source_row = origin.get("source_row")
        if primitive.kind != "add_text" or not dataset_name or not field or source_row is None:
            continue
        cells = raw.get(dataset_name, {}).get(int(source_row))
        if cells is None or field not in cells:
            issues.append(
                f"{primitive.id}: no source cell is recorded for row {source_row} "
                f"field {field!r} of dataset {dataset_name!r}"
            )
            continue
        cell = cells[field]
        scale = scales.get(dataset_name, {}).get(field, 1.0)
        if isinstance(cell, str) or scale == 1.0:
            expected = format_cell(cell)
        else:
            # A declared unit conversion is part of the source contract; the
            # drawing shows the converted value and says so in conversions.
            expected = format_cell(float(cell) * scale)
        position = primitive.params.get("position")
        candidates = [
            entity for entity in texts
            if _points_close(position, entity["geometry"].get("TextAlignmentPoint"), tolerance)
            or _points_close(position, entity["geometry"].get("InsertionPoint"), tolerance)
        ]
        checked += 1
        if not candidates:
            issues.append(
                f"source row {source_row} field {field!r}: no text entity was saved at "
                f"{position} to carry {expected!r}"
            )
            continue
        drawn = [str(entity["geometry"].get("TextString", "")) for entity in candidates]
        if expected not in drawn:
            issues.append(
                f"source row {source_row} field {field!r} of {dataset_name!r}: the source "
                f"cell is {cell!r} so {expected!r} was expected at {position}, but the saved "
                f"drawing holds {drawn!r}"
            )
            continue
        if len(matched) < 10:
            matched.append({
                "source_row": source_row, "field": field, "source_cell": cell,
                "expected": expected, "saved": expected, "position": position,
                "handle": candidates[0]["handle"], "layer": candidates[0]["layer"],
            })

    if checked != expected_total:
        issues.append(
            f"{checked} of {expected_total} displayed source value(s) were checked. A "
            "verification stage that checks fewer values than the drawing contains "
            "cannot be evidence for the rest."
        )
    return {
        "passed": not issues,
        "values_checked": checked,
        "values_expected": expected_total,
        "datasets": sorted(datasets),
        "issues": issues[:40],
        "matched_sample": matched,
        "method": "source cell -> saved DWG text, located by position",
        "note": (
            "the program draws no values from a dataset, so there was nothing to "
            "compare" if expected_total == 0 else ""
        ),
    }
