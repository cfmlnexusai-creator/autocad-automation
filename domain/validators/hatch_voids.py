"""Material claimed where the part has none.

A section hatch states that the region it fills is solid. If a hole, a slot or
a boss sits inside that boundary and was not declared as an island, the drawing
says there is steel where there is a void. It is a straightforward engineering
falsehood, and nothing else catches it: every entity matches its own primitive,
the layer counts agree, and the fault contains no number for the stated-value
check to read.

So this compares the hatch boundary against the geometry drawn around it. A
closed shape wholly inside the boundary and outside every declared island is
reported, with the island it should have been.

Only closed shapes are considered. A line, a dimension or a label crossing a
hatched region is ordinary draughting and claims nothing about material.
"""

from __future__ import annotations

import math
from typing import Any

#: A vertex this close to the boundary is treated as on it rather than inside,
#: so a shape drawn as the boundary itself is not reported against itself.
ON_BOUNDARY = 1e-6

#: Below this fraction of the hatch area, a closed shape is more likely to be a
#: symbol or a label box than a void worth reporting.
MIN_AREA_FRACTION = 1e-4

#: Resolution a circular void is taken round at. It must match the expander,
#: or the same hole sampled twice would not be recognised as its own island.
CIRCLE_SEGMENTS = 32

#: Primitive kinds that bound an area and therefore can represent a void.
CLOSED_KINDS = frozenset({"draw_circle", "draw_rectangle", "draw_polygon", "draw_polyline"})


def _polygon(points) -> list[tuple[float, float]]:
    return [(float(p[0]), float(p[1])) for p in points]


def polygon_area(points) -> float:
    pts = _polygon(points)
    total = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def point_in_polygon(point, polygon) -> bool:
    """Ray casting. A point on the edge counts as inside."""
    x, y = float(point[0]), float(point[1])
    pts = _polygon(polygon)
    inside = False
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        # On this edge?
        if _distance_to_segment((x, y), (x1, y1), (x2, y2)) <= ON_BOUNDARY:
            return True
        if (y1 > y) != (y2 > y):
            crossing = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < crossing:
                inside = not inside
    return inside


def _distance_to_segment(p, a, b) -> float:
    px, py = p
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _circle_points(centre, radius: float, count: int = CIRCLE_SEGMENTS) -> list[tuple[float, float]]:
    cx, cy = float(centre[0]), float(centre[1])
    return [
        (cx + radius * math.cos(2 * math.pi * i / count),
         cy + radius * math.sin(2 * math.pi * i / count))
        for i in range(count)
    ]


def _outline(primitive) -> tuple[list[tuple[float, float]], float] | None:
    """The closed outline a primitive bounds, and its area."""
    params = primitive.params or {}
    if primitive.kind == "draw_circle":
        centre, radius = params.get("center"), params.get("radius")
        if centre is None or not radius:
            return None
        return _circle_points(centre, float(radius)), math.pi * float(radius) ** 2
    if primitive.kind in ("draw_rectangle", "draw_polygon", "draw_polyline"):
        if not params.get("closed"):
            return None
        points = params.get("points") or []
        if len(points) < 3:
            return None
        outline = _polygon(points)
        return outline, polygon_area(outline)
    return None


def _wholly_inside(outline, polygon) -> bool:
    return all(point_in_polygon(point, polygon) for point in outline)


def _same_ring(a, b, tolerance: float = 1e-6) -> bool:
    """True when two outlines enclose the same region, however they are ordered."""
    if len(a) != len(b):
        return False
    rounded_a = sorted((round(x / tolerance), round(y / tolerance)) for x, y in a)
    rounded_b = sorted((round(x / tolerance), round(y / tolerance)) for x, y in b)
    return rounded_a == rounded_b


def check_hatch_voids(plan, program) -> list[dict[str, Any]]:
    """Closed geometry inside a hatch that was never declared as an island."""
    hatches = [op for op in plan.operations if op.type == "add_hatch"]
    if not hatches:
        return []

    findings: list[dict[str, Any]] = []
    drawn = {p.plan_operation_id: p for p in program.primitives if p.kind == "add_hatch"}

    for hatch in hatches:
        # Read the islands from the expanded primitive, not the plan operation:
        # islands named through island_operations are resolved during expansion
        # and are not in the operation at all.
        primitive = drawn.get(hatch.id)
        params = (primitive.params if primitive else None) or {}
        boundary = _polygon(params.get("points") or hatch.points)
        if len(boundary) < 3:
            continue
        boundary_area = polygon_area(boundary)
        if boundary_area <= 0:
            continue
        rings = params.get("islands") if primitive else (hatch.islands or [])
        islands = [_polygon(ring) for ring in (rings or []) if len(ring) >= 3]

        undeclared: list[dict[str, Any]] = []
        for primitive in program.primitives:
            if primitive.plan_operation_id == hatch.id:
                continue
            if primitive.kind not in CLOSED_KINDS:
                continue
            found = _outline(primitive)
            if found is None:
                continue
            outline, area = found
            if area < boundary_area * MIN_AREA_FRACTION or area >= boundary_area:
                continue
            if _same_ring(outline, boundary):
                continue
            if not _wholly_inside(outline, boundary):
                continue
            if any(_wholly_inside(outline, island) or _same_ring(outline, island)
                   for island in islands):
                continue
            undeclared.append({
                "operation_id": primitive.plan_operation_id,
                "primitive_id": primitive.id,
                "kind": primitive.kind,
                "layer": primitive.layer,
                "area": round(area, 4),
            })

        if undeclared:
            findings.append({
                "operation_id": hatch.id,
                "layer": hatch.layer,
                "pattern": hatch.pattern,
                "boundary_area": round(boundary_area, 4),
                "declared_islands": len(islands),
                "undeclared_voids": undeclared[:20],
                "message": (
                    f"hatch {hatch.id} fills a region containing "
                    f"{len(undeclared)} closed shape(s) that are not declared as "
                    "islands, so the drawing shows material where those features "
                    "are. Add each one to the hatch's islands, or explain why it "
                    "is solid."
                ),
            })
    return findings
