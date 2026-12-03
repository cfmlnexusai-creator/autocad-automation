"""Geometry calculation tools.

Arithmetic the drawing depends on happens here, in Python, rather than in the
model. The AI decides *what* to calculate; these return the exact numbers.
"""

from __future__ import annotations

from typing import Any

from domain import geometry as geo
from infrastructure.logging.setup import get_logger

log = get_logger("mcp.geometry")


def _ok(**payload: Any) -> dict[str, Any]:
    return {"ok": True, **payload}


def _err(message: str, **details: Any) -> dict[str, Any]:
    return {
        "ok": False,
        "error": {
            "code": "GEOMETRY_ERROR",
            "layer": "domain.geometry",
            "message": message,
            "details": details,
        },
    }


def register(mcp) -> None:
    @mcp.tool()
    def calculate_distance(point_a: list[float], point_b: list[float]) -> dict[str, Any]:
        """Straight-line distance between two points.

        Args:
            point_a: [x, y].
            point_b: [x, y].
        """
        try:
            return _ok(distance=geo.distance(point_a, point_b))
        except Exception as exc:
            return _err(str(exc))

    @mcp.tool()
    def calculate_midpoint(point_a: list[float], point_b: list[float]) -> dict[str, Any]:
        """Midpoint of two points.

        Args:
            point_a: [x, y].
            point_b: [x, y].
        """
        try:
            return _ok(point=geo.midpoint(point_a, point_b))
        except Exception as exc:
            return _err(str(exc))

    @mcp.tool()
    def calculate_offset(
        point: list[float] | None = None,
        dx: float = 0.0,
        dy: float = 0.0,
        line_start: list[float] | None = None,
        line_end: list[float] | None = None,
        distance: float | None = None,
    ) -> dict[str, Any]:
        """Offset a point by dx/dy, or offset a line perpendicularly.

        For a line, a positive distance offsets to the left of start->end.

        Args:
            point: Point to offset, [x, y].
            dx: X offset, when offsetting a point.
            dy: Y offset, when offsetting a point.
            line_start: Start of the line to offset.
            line_end: End of the line to offset.
            distance: Perpendicular offset distance, when offsetting a line.
        """
        try:
            if point is not None:
                return _ok(point=geo.offset_point(point, dx, dy))
            if line_start is not None and line_end is not None and distance is not None:
                start, end = geo.offset_line(line_start, line_end, distance)
                return _ok(start=start, end=end)
            return _err("provide either point(+dx,dy) or line_start+line_end+distance")
        except Exception as exc:
            return _err(str(exc))

    @mcp.tool()
    def calculate_intersection(
        line_a_start: list[float],
        line_a_end: list[float],
        line_b_start: list[float],
        line_b_end: list[float],
    ) -> dict[str, Any]:
        """Intersection of two infinite lines, or null when they are parallel.

        Args:
            line_a_start: First line's start point.
            line_a_end: First line's end point.
            line_b_start: Second line's start point.
            line_b_end: Second line's end point.
        """
        try:
            point = geo.line_intersection(line_a_start, line_a_end, line_b_start, line_b_end)
            return _ok(point=point, parallel=point is None)
        except Exception as exc:
            return _err(str(exc))

    @mcp.tool()
    def calculate_rectangle_vertices(
        width: float,
        height: float,
        center: list[float] | None = None,
        corner: list[float] | None = None,
    ) -> dict[str, Any]:
        """Four corners of an axis-aligned rectangle, counter-clockwise from the
        lower left. Give a centre or a lower-left corner.

        You usually do NOT need this. draw_rectangle takes two opposite corners
        directly, and draw_rectangles_from_data sizes every rectangle from the
        input file by itself. Reach for this only when you need the four
        vertices for a draw_polyline.

        Args:
            width: Width along X.
            height: Height along Y.
            center: Rectangle centre, [x, y].
            corner: Lower-left corner, [x, y].
        """
        try:
            anchor = "center" if center is not None else "corner"
            return _ok(
                points=geo.rectangle_vertices(
                    center=center, corner=corner, width=width, height=height, anchor=anchor
                )
            )
        except Exception as exc:
            return _err(str(exc))

    @mcp.tool()
    def calculate_grid_positions(
        start: float = 0.0,
        count: int = 0,
        spacing: float | None = None,
        spacings: list[float] | None = None,
        from_values: list[float] | None = None,
        tolerance: float = 1.0,
    ) -> dict[str, Any]:
        """Positions along one axis.

        Three ways to use it: equal bays (start + count + spacing), explicit bay
        widths (start + spacings), or derive the distinct axes from a list of
        existing coordinates (from_values) -- which is how grid lines are placed
        through columns read from a client's file.

        Args:
            start: First position.
            count: Number of positions, for equal spacing.
            spacing: Equal bay spacing.
            spacings: Explicit list of bay widths.
            from_values: Existing coordinates to cluster into distinct axes.
            tolerance: Values within this distance count as the same axis.
        """
        try:
            if from_values:
                positions = geo.cluster_values(from_values, tolerance)
            else:
                positions = geo.grid_positions(start, count, spacing, spacings)
            return _ok(
                positions=positions,
                count=len(positions),
                labels=[geo.grid_label(i) for i in range(len(positions))],
            )
        except Exception as exc:
            return _err(str(exc))

    @mcp.tool()
    def calculate_point_on_circle(
        center: list[float], angle: float,
        radius: float | None = None, diameter: float | None = None,
    ) -> dict[str, Any]:
        """The exact point at an angle on a circle, with the circle's sizes.

        Give a radius or a diameter, not both. Use this for the first item of a
        polar arrangement -- a bolt circle, a ring of piles, radial bars -- then
        place the rest with one array_pattern using a polar placement about the
        same centre.

        Args:
            center: [x, y] centre of the circle.
            angle: Degrees counter-clockwise from +X.
            radius: Circle radius. Give this or diameter.
            diameter: Circle diameter, e.g. a stated pitch circle diameter.
        """
        if (radius is None) == (diameter is None):
            return _err("Give exactly one of radius or diameter.")
        try:
            size = float(radius) if radius is not None else float(diameter) / 2.0
            if size <= 0:
                return _err("The circle must have a positive size.")
            return _ok(
                point=geo.point_on_circle(center, size, angle),
                radius=size,
                diameter=size * 2.0,
                center=[float(center[0]), float(center[1])],
                angle=float(angle),
            )
        except Exception as exc:
            return _err(str(exc))

    @mcp.tool()
    def calculate_polar_positions(
        center: list[float], count: int, angle: float = 0.0,
        radius: float | None = None, diameter: float | None = None,
        fill_angle: float = 360.0,
    ) -> dict[str, Any]:
        """Every position in a polar arrangement, and the array rule that draws it.

        Returns the positions so they can be checked, and `array_pattern` so the
        drawing is one operation rather than one per item: Python then recomputes
        every placement from the rule, and the count and the pitch circle stay
        stated values that verification can check.

        Args:
            center: [x, y] centre of the arrangement.
            count: How many items.
            angle: Degrees to the first item, counter-clockwise from +X.
            radius: Radius to the items. Give this or diameter.
            diameter: Diameter of the circle the items sit on.
            fill_angle: Total sweep in degrees. 360 spaces them all the way round.
        """
        if (radius is None) == (diameter is None):
            return _err("Give exactly one of radius or diameter.")
        try:
            size = float(radius) if radius is not None else float(diameter) / 2.0
            if size <= 0:
                return _err("The arrangement must have a positive radius.")
            if count < 1:
                return _err("count must be at least 1.")
            first = geo.point_on_circle(center, size, angle)
            offsets = geo.polar_array_angles(int(count), float(fill_angle))
            positions = [
                geo.point_on_circle(center, size, float(angle) + offset)
                for offset in offsets
            ]
            return _ok(
                positions=positions,
                first_position=first,
                angles=[float(angle) + offset for offset in offsets],
                radius=size,
                diameter=size * 2.0,
                array_pattern={
                    "shape_position": first,
                    "placement": {
                        "pattern": "polar",
                        "center": [float(center[0]), float(center[1])],
                        "count": int(count),
                        "fill_angle": float(fill_angle),
                        "rotate_items": False,
                    },
                },
                note=(
                    "Draw this with one array_pattern: put the shape at "
                    "first_position and use the placement shown. Do not emit one "
                    "operation per position."
                ),
            )
        except Exception as exc:
            return _err(str(exc))

    @mcp.tool()
    def calculate_bounding_box(points: list[list[float]]) -> dict[str, Any]:
        """Bounding box [min_x, min_y, max_x, max_y] of a list of points.

        Args:
            points: List of [x, y] points.
        """
        try:
            box = geo.bounding_box(points)
            return _ok(
                bounding_box=box,
                width=box[2] - box[0],
                height=box[3] - box[1],
                center=[(box[0] + box[2]) / 2, (box[1] + box[3]) / 2],
            )
        except Exception as exc:
            return _err(str(exc))
