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


def polygon_vertices(
    center, radius: float, sides: int, rotation: float = 0.0,
    measures: str = "to_vertex",
) -> list[list[float]]:
    """Vertices of a regular polygon, counter-clockwise from ``rotation``.

    ``measures`` says what ``radius`` is measured to. ``to_vertex`` puts the
    corners on that circle; ``to_edge`` puts the middle of each edge on it, so
    twice the radius is the across-flats size of a nut or a machined boss.
    """
    if sides < 3:
        raise ValueError("a polygon needs at least 3 sides")
    if radius <= 0:
        raise ValueError("radius must be positive")
    cx, cy = _xy(center)
    if measures not in ("to_vertex", "to_edge"):
        raise ValueError("measures must be to_vertex or to_edge")
    circumradius = (float(radius) if measures == "to_vertex"
                    else float(radius) / math.cos(math.pi / sides))
    step = 2.0 * math.pi / sides
    start = math.radians(float(rotation))
    return [
        [cx + circumradius * math.cos(start + i * step),
         cy + circumradius * math.sin(start + i * step)]
        for i in range(sides)
    ]


def polygon_area(points) -> float:
    """Unsigned area of a closed polygon by the shoelace formula.

    Used to predict the area AutoCAD will report for a hatch, which is the one
    readback that cannot pass while a boundary is open or an island is missing.
    """
    pts = [_xy(p) for p in points]
    if len(pts) < 3:
        raise ValueError("a polygon needs at least 3 points")
    total = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def point_on_circle(center, radius: float, angle: float) -> list[float]:
    """The point at ``angle`` degrees on a circle. Exact, so a radial dimension
    measures the radius it was asked for rather than a rounded chord point."""
    cx, cy = _xy(center)
    theta = math.radians(float(angle))
    return [cx + float(radius) * math.cos(theta), cy + float(radius) * math.sin(theta)]


def rotate_point(p, origin, angle: float) -> list[float]:
    x, y = _xy(p)
    ox, oy = _xy(origin)
    theta = math.radians(float(angle))
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    dx, dy = x - ox, y - oy
    return [ox + dx * cos_t - dy * sin_t, oy + dx * sin_t + dy * cos_t]


def rectangular_array_offsets(
    rows: int, columns: int, row_spacing: float, column_spacing: float
) -> list[list[float]]:
    """Translation offsets for a rectangular array, row-major from (0, 0)."""
    if rows < 1 or columns < 1:
        raise ValueError("rows and columns must be at least 1")
    if rows > 1 and row_spacing == 0:
        raise ValueError("a multi-row array needs a non-zero row spacing")
    if columns > 1 and column_spacing == 0:
        raise ValueError("a multi-column array needs a non-zero column spacing")
    return [
        [column * float(column_spacing), row * float(row_spacing)]
        for row in range(rows)
        for column in range(columns)
    ]


def polar_array_angles(count: int, fill_angle: float = 360.0) -> list[float]:
    """Rotation angles for a polar array, in degrees from the first placement.

    A full circle divides by ``count`` so the last item does not land on the
    first; a partial sweep divides by ``count - 1`` so the first and last items
    sit on the ends of the sweep.
    """
    if count < 1:
        raise ValueError("count must be at least 1")
    if count == 1:
        return [0.0]
    sweep = float(fill_angle)
    divisor = count if abs(abs(sweep) - 360.0) < 1e-9 else count - 1
    return [sweep * i / divisor for i in range(count)]


def points_along_path(points, count: int, include_ends: bool = True) -> list[list[float]]:
    """``count`` positions spaced equally along a polyline path by arc length."""
    path = [_xy(p) for p in points]
    if len(path) < 2:
        raise ValueError("a path needs at least 2 points")
    if count < 1:
        raise ValueError("count must be at least 1")
    segments = [math.dist(a, b) for a, b in zip(path, path[1:])]
    total = sum(segments)
    if total <= 0:
        raise ValueError("a path of zero length cannot be divided")
    if count == 1:
        fractions = [0.0 if include_ends else 0.5]
    elif include_ends:
        fractions = [i / (count - 1) for i in range(count)]
    else:
        fractions = [(i + 1) / (count + 1) for i in range(count)]

    out: list[list[float]] = []
    for fraction in fractions:
        target = fraction * total
        travelled = 0.0
        for (ax, ay), (bx, by), length in zip(path, path[1:], segments):
            if travelled + length >= target - 1e-12 or length == 0:
                ratio = 0.0 if length == 0 else (target - travelled) / length
                out.append([ax + (bx - ax) * ratio, ay + (by - ay) * ratio])
                break
            travelled += length
        else:  # pragma: no cover - the loop always breaks on the last segment
            out.append(list(path[-1]))
    return out
