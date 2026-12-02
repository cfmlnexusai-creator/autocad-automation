"""Pure geometry. No I/O, no CAD, no AI.

These functions are also what the AI reaches for through the MCP geometry
tools, so that arithmetic the drawing depends on is done here rather than by
the model.
"""

from __future__ import annotations

import math

Point = tuple[float, float]


def _xy(p) -> Point:
    return (float(p[0]), float(p[1]))


def distance(a, b) -> float:
    (ax, ay), (bx, by) = _xy(a), _xy(b)
    return math.hypot(bx - ax, by - ay)


def midpoint(a, b) -> list[float]:
    (ax, ay), (bx, by) = _xy(a), _xy(b)
    return [(ax + bx) / 2.0, (ay + by) / 2.0]


def offset_point(p, dx: float, dy: float) -> list[float]:
    x, y = _xy(p)
    return [x + float(dx), y + float(dy)]


def offset_line(a, b, distance_: float) -> list[list[float]]:
    """Offset a segment perpendicularly. Positive is to the left of a->b."""
    (ax, ay), (bx, by) = _xy(a), _xy(b)
    length = math.hypot(bx - ax, by - ay)
    if length == 0:
        raise ValueError("cannot offset a zero-length line")
    nx, ny = -(by - ay) / length, (bx - ax) / length
    d = float(distance_)
    return [[ax + nx * d, ay + ny * d], [bx + nx * d, by + ny * d]]


def line_intersection(a1, a2, b1, b2) -> list[float] | None:
    """Intersection of two infinite lines, or None if they are parallel."""
    (x1, y1), (x2, y2) = _xy(a1), _xy(a2)
    (x3, y3), (x4, y4) = _xy(b1), _xy(b2)
    denom = (x1 - x2) * (y3 - y4) - (y1 - y2) * (x3 - x4)
    if abs(denom) < 1e-12:
        return None
    px = ((x1 * y2 - y1 * x2) * (x3 - x4) - (x1 - x2) * (x3 * y4 - y3 * x4)) / denom
    py = ((x1 * y2 - y1 * x2) * (y3 - y4) - (y1 - y2) * (x3 * y4 - y3 * x4)) / denom
    return [px, py]


def rectangle_vertices(
    center=None, width: float = 0.0, height: float = 0.0, corner=None, anchor: str = "center"
) -> list[list[float]]:
    """Four corners, counter-clockwise from the lower left.

    Give either a centre or a lower-left corner, plus width and height.
    """
    if width <= 0 or height <= 0:
        raise ValueError("width and height must be positive")
    if center is not None and anchor == "center":
        cx, cy = _xy(center)
        x0, y0 = cx - width / 2.0, cy - height / 2.0
    elif corner is not None or center is not None:
        x0, y0 = _xy(corner if corner is not None else center)
    else:
        raise ValueError("provide either center or corner")
    return [[x0, y0], [x0 + width, y0], [x0 + width, y0 + height], [x0, y0 + height]]


def rectangle_from_corners(c1, c2) -> list[list[float]]:
    (x1, y1), (x2, y2) = _xy(c1), _xy(c2)
    lo_x, hi_x = min(x1, x2), max(x1, x2)
    lo_y, hi_y = min(y1, y2), max(y1, y2)
    return [[lo_x, lo_y], [hi_x, lo_y], [hi_x, hi_y], [lo_x, hi_y]]


def grid_positions(
    start: float, count: int, spacing: float | None = None, spacings: list[float] | None = None
) -> list[float]:
    """Positions along one axis, from equal or explicit bay spacings."""
    if count < 1:
        raise ValueError("count must be at least 1")
    if spacings:
        out = [float(start)]
        for s in spacings:
            out.append(out[-1] + float(s))
        return out
    if spacing is None:
        raise ValueError("provide either spacing or spacings")
    return [float(start) + i * float(spacing) for i in range(count)]


def cluster_values(values: list[float], tolerance: float = 1.0) -> list[float]:
    """Distinct values within a tolerance -- used to infer grid axes from data."""
    out: list[float] = []
    for v in sorted(float(x) for x in values):
        if not out or abs(v - out[-1]) > tolerance:
            out.append(v)
    return out


def bounding_box(points) -> list[float]:
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    if not xs:
        raise ValueError("no points")
    return [min(xs), min(ys), max(xs), max(ys)]


def grid_label(index: int) -> str:
    """0 -> A, 1 -> B, ... 26 -> AA."""
    label = ""
    index += 1
    while index > 0:
        index, rem = divmod(index - 1, 26)
        label = chr(ord("A") + rem) + label
    return label


def boxes_overlap(a, b, tolerance: float = 1e-6) -> bool:
    return (
        a[0] < b[2] - tolerance
        and b[0] < a[2] - tolerance
        and a[1] < b[3] - tolerance
        and b[1] < a[3] - tolerance
    )
