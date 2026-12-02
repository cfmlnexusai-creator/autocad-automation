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


def _compare_geometry(
    kind: str, params: dict, geometry: dict, tolerance: float = TOLERANCE
) -> list[str]:
    """Return a list of human-readable differences, empty when it matches."""
    problems: list[str] = []

    if kind == "draw_line":
        if not _points_close(params["start"], geometry.get("start"), tolerance):
            problems.append(f"start {params['start']} != {geometry.get('start')}")
        if not _points_close(params["end"], geometry.get("end"), tolerance):
            problems.append(f"end {params['end']} != {geometry.get('end')}")

    elif kind in ("draw_polyline", "draw_rectangle"):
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
            primitive.kind, primitive.params, entity.geometry, tolerance
        )
        bounds = (primitive.derivation or {}).get("cell_bounds")
        if bounds and method == "autocad_readback":
            lo = entity.geometry.get("bounds_min")
            hi = entity.geometry.get("bounds_max")
            if (lo is None or hi is None or lo[0] < bounds[0] - tolerance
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
