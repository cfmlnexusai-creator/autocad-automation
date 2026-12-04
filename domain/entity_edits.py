"""Native entity edits: the change contract and the expected geometry after it.

Section 13 asks for move, rotate, scale, mirror, copy, offset and delete on an
existing drawing. The hard part is not asking AutoCAD to do it -- `Move` and
`Rotate` are one COM call. The hard part is knowing, independently of AutoCAD,
what the drawing should look like afterwards, so the saved file can be checked
rather than trusted.

So every edit here computes its own expected result from the inspected
geometry. The applied drawing is then compared against that prediction, and an
edit whose outcome cannot be predicted exactly is not offered at all.

Trim, extend, break, join and stretch are deliberately absent: their results
depend on AutoCAD's own curve intersection, so a prediction would be a second
implementation of its geometry engine and a mismatch would prove nothing.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

HANDLE = r"^[0-9A-F]{1,16}$"

#: Geometry properties that hold a point in model space.
POINT_PROPERTIES = frozenset({
    "StartPoint", "EndPoint", "Center", "InsertionPoint", "TextAlignmentPoint",
    "TextPosition", "ExtLine1Point", "ExtLine2Point", "Target",
})

#: Properties holding a direction and magnitude rather than a position: rotated
#: and scaled, never translated.
VECTOR_PROPERTIES = frozenset({"MajorAxis"})

#: Properties holding a length, scaled with the entity.
LENGTH_PROPERTIES = frozenset({"Radius", "Height", "Width", "PatternScale"})

#: Properties holding an angle in radians, turned with the entity.
RADIAN_ANGLE_PROPERTIES = frozenset({"Rotation", "StartAngle", "EndAngle", "TwistAngle"})

#: Properties holding an angle in degrees.
DEGREE_ANGLE_PROPERTIES = frozenset({"PatternAngle"})

#: Properties left alone by a planar edit.
INVARIANT_PROPERTIES = frozenset({
    "Normal", "Closed", "Bulges", "TextString", "TagString", "PromptString",
    "StyleName", "Alignment", "AttachmentPoint", "Name", "EffectiveName",
    "PatternName", "NumberOfLoops", "AssociativeHatch", "Constant", "Type",
    "ArrowheadType", "Degree", "Knots", "Weights", "RadiusRatio",
    "StartParameter", "EndParameter", "Measurement", "TextOverride",
    "Attributes", "Direction", "CustomScale", "Clipped", "ViewportOn",
})


# --------------------------------------------------------------------------- #
# change contract
# --------------------------------------------------------------------------- #


class _Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    handle: str = Field(pattern=HANDLE)


class MoveEntity(_Edit):
    kind: Literal["move"]
    dx: float
    dy: float


class CopyEntity(_Edit):
    kind: Literal["copy"]
    dx: float
    dy: float


class RotateEntity(_Edit):
    kind: Literal["rotate"]
    base_point: list[float] = Field(min_length=2, max_length=2)
    angle_degrees: float


class ScaleEntity(_Edit):
    kind: Literal["scale"]
    base_point: list[float] = Field(min_length=2, max_length=2)
    factor: float = Field(gt=0)


class DeleteEntity(_Edit):
    kind: Literal["delete"]


class SetEntityLayer(_Edit):
    kind: Literal["set_layer"]
    new_layer: str = Field(min_length=1, max_length=255)


EntityEdit = Annotated[
    Union[MoveEntity, CopyEntity, RotateEntity, ScaleEntity, DeleteEntity, SetEntityLayer],
    Field(discriminator="kind"),
]

#: Edits that add an entity rather than change one in place.
ADDITIVE_KINDS = frozenset({"copy"})


# --------------------------------------------------------------------------- #
# planar transform
# --------------------------------------------------------------------------- #


class PlanarTransform:
    """A rotation, uniform scale and translation about a base point."""

    def __init__(self, dx: float = 0.0, dy: float = 0.0, angle: float = 0.0,
                 scale: float = 1.0, base: tuple[float, float] = (0.0, 0.0)) -> None:
        self.dx, self.dy = float(dx), float(dy)
        self.angle = float(angle)          # radians
        self.scale = float(scale)
        self.base = (float(base[0]), float(base[1]))

    def point(self, p) -> list[float]:
        x, y = float(p[0]) - self.base[0], float(p[1]) - self.base[1]
        cos, sin = math.cos(self.angle), math.sin(self.angle)
        rx = (x * cos - y * sin) * self.scale
        ry = (x * sin + y * cos) * self.scale
        out = [rx + self.base[0] + self.dx, ry + self.base[1] + self.dy]
        if len(p) > 2:
            out.append(float(p[2]))
        return out

    def vector(self, v) -> list[float]:
        """A direction has no position: rotated and scaled, never translated."""
        x, y = float(v[0]), float(v[1])
        cos, sin = math.cos(self.angle), math.sin(self.angle)
        out = [(x * cos - y * sin) * self.scale, (x * sin + y * cos) * self.scale]
        if len(v) > 2:
            out.append(float(v[2]) * self.scale)
        return out

    def length(self, value: float) -> float:
        return float(value) * self.scale

    def radians(self, value: float) -> float:
        return (float(value) + self.angle) % (2 * math.pi)

    def degrees(self, value: float) -> float:
        return (float(value) + math.degrees(self.angle)) % 360.0


def transform_for(edit) -> PlanarTransform:
    kind = edit.kind
    if kind in ("move", "copy"):
        return PlanarTransform(dx=edit.dx, dy=edit.dy)
    if kind == "rotate":
        return PlanarTransform(angle=math.radians(edit.angle_degrees), base=tuple(edit.base_point))
    if kind == "scale":
        return PlanarTransform(scale=edit.factor, base=tuple(edit.base_point))
    raise ValueError(f"{kind} is not a geometric transform")


def transform_geometry(geometry: dict[str, Any], transform: PlanarTransform,
                       entity_type: str) -> dict[str, Any]:
    """Apply a planar transform to one inspected entity's geometry."""
    out: dict[str, Any] = {}
    for name, value in geometry.items():
        if name in INVARIANT_PROPERTIES or value is None:
            out[name] = value
        elif name == "Coordinates":
            out[name] = _transform_coordinates(value, transform, entity_type)
        elif name in ("ControlPoints", "FitPoints"):
            out[name] = _transform_coordinates(value, transform, "AcDb3dPolyline")
        elif name == "BoundingBox":
            # Recomputed by AutoCAD from the glyphs; a prediction of it would be
            # a prediction of font metrics, so it is dropped from the comparison.
            continue
        elif name in POINT_PROPERTIES:
            out[name] = tuple(transform.point(value))
        elif name in VECTOR_PROPERTIES:
            out[name] = tuple(transform.vector(value))
        elif name in LENGTH_PROPERTIES:
            out[name] = transform.length(value)
        elif name in RADIAN_ANGLE_PROPERTIES:
            out[name] = transform.radians(value)
        elif name in DEGREE_ANGLE_PROPERTIES:
            out[name] = transform.degrees(value)
        elif name == "Elevation":
            out[name] = value
        elif name == "Area":
            out[name] = float(value) * transform.scale ** 2
        elif name in ("XScaleFactor", "YScaleFactor", "ZScaleFactor", "ScaleFactor"):
            out[name] = float(value) * transform.scale
        else:
            out[name] = value
    return out


def _transform_coordinates(flat, transform: PlanarTransform, entity_type: str):
    stride = 2 if entity_type == "AcDbPolyline" else 3
    values = list(flat)
    if len(values) % stride:
        # An unexpected stride is left untouched rather than silently mangled.
        return tuple(values)
    out: list[float] = []
    for index in range(0, len(values), stride):
        point = values[index:index + stride]
        moved = transform.point(point)
        out.extend(moved[:stride])
    return tuple(out)


# --------------------------------------------------------------------------- #
# what the drawing should look like afterwards
# --------------------------------------------------------------------------- #


#: Entity types a geometric transform is predicted for. A type whose geometry
#: the inspector does not fully read cannot be verified, so it is refused.
TRANSFORMABLE_TYPES = frozenset({
    "AcDbLine", "AcDbPolyline", "AcDb2dPolyline", "AcDb3dPolyline",
    "AcDbCircle", "AcDbArc", "AcDbEllipse", "AcDbText", "AcDbMText",
    "AcDbBlockReference", "AcDbPoint",
})


def describe_support() -> dict[str, Any]:
    """What this module can and cannot do, for capability reporting."""
    return {
        "supported_edits": ["move", "copy", "rotate", "scale", "delete", "set_layer"],
        "transformable_types": sorted(TRANSFORMABLE_TYPES),
        "unsupported_edits": {
            "mirror": "reflection reverses polyline bulges and text direction; "
                      "not predicted exactly, so not offered",
            "offset": "AutoCAD decides the offset side and joins the result",
            "trim": "depends on AutoCAD curve intersection",
            "extend": "depends on AutoCAD curve intersection",
            "break": "depends on AutoCAD curve intersection",
            "join": "depends on AutoCAD tolerance for coincident ends",
            "stretch": "depends on a crossing-window selection, not a handle",
        },
    }
