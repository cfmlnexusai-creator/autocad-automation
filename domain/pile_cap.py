"""Drafting contract for confirmed rectangular pile-cap plan inputs."""
from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, TypeAdapter, model_validator

from domain.models.operations import Operation

Point2D = tuple[FiniteFloat, FiniteFloat]
OPERATIONS = TypeAdapter(list[Operation])


class DraftingInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Footprint(DraftingInput):
    corner: Point2D
    size: tuple[FiniteFloat, FiniteFloat]

    @model_validator(mode="after")
    def positive_size(self):
        if min(self.size) <= 0:
            raise ValueError("Footprint width and depth must be positive")
        return self


class Pile(DraftingInput):
    center: Point2D
    diameter: FiniteFloat = Field(gt=0)


class ReinforcementGroup(DraftingInput):
    mark: str = Field(min_length=1, max_length=24)
    diameter: FiniteFloat = Field(gt=0)
    path: list[Point2D] = Field(min_length=2, max_length=200)
    bulges: list[FiniteFloat] | None = None
    closed: bool = False
    step: Point2D
    count: int = Field(ge=1, le=500)
    layer: str
    callout: str = Field(min_length=1, max_length=120)
    callout_at: Point2D

    @model_validator(mode="after")
    def approved_distribution(self):
        if self.count > 1 and self.step == (0, 0):
            raise ValueError("Repeated bars must have a nonzero approved step")
        endpoints = self.path[1:] + (self.path[:1] if self.closed else [])
        if any(a == b for a, b in zip(self.path, endpoints)):
            raise ValueError("Approved bar paths must have distinct adjacent endpoints")
        return self


class PileCapPlanInput(DraftingInput):
    """An approved plan-view brief. Sections and bend design are separate inputs."""

    units: Literal["mm"]
    datum: str = Field(min_length=1)
    source_revision: str = Field(min_length=1)
    approval_reference: str = Field(min_length=1)
    unresolved_conflicts: list[str]
    cap: Footprint
    piles: list[Pile] = Field(min_length=1)
    column: Footprint
    cover: FiniteFloat = Field(gt=0)
    groups: list[ReinforcementGroup] = Field(min_length=1, max_length=50)
    cap_layer: str
    pile_layer: str
    column_layer: str
    callout_layer: str
    callout_height: FiniteFloat = Field(gt=0)

    @model_validator(mode="after")
    def confirmed_scope(self):
        if self.unresolved_conflicts:
            raise ValueError("Resolve the listed engineering source conflicts before drafting")
        if 2 * self.cover >= min(self.cap.size):
            raise ValueError("Cover must leave a nonempty cap interior")
        if sum(group.count for group in self.groups) > 2500:
            raise ValueError("The approved run exceeds the supported plan entity count")
        return self


class SlabShoulders(DraftingInput):
    left_extension: FiniteFloat = Field(gt=0)
    right_extension: FiniteFloat = Field(gt=0)
    thickness: FiniteFloat = Field(gt=0)


class SectionMembers(PileCapPlanInput):
    """A vertical cut uses explicitly authored pile projections below the cap."""
    piles: list[Pile] = Field(max_length=0)
    slab: SlabShoulders | None = None
    show_pile_break: bool = False
    pile_sections: list[Footprint] = Field(min_length=1)

    @model_validator(mode="after")
    def aligned_section_members(self):
        if self.slab and self.slab.thickness >= self.cap.size[1]:
            raise ValueError("Slab thickness must be less than cap depth")
        left, soffit = self.cap.corner
        right = left + self.cap.size[0]
        top = soffit + self.cap.size[1]
        x, y = self.column.corner
        if x < left or x + self.column.size[0] > right or abs(y-top) > 1e-6:
            raise ValueError("The section support must meet the top of the cap within its width")
        for pier in self.pile_sections:
            x, y = pier.corner
            if x < left or x + pier.size[0] > right or abs(y + pier.size[1] - soffit) > 1e-6:
                raise ValueError("Each section pile must meet the soffit within the cap width")
        return self


def _within_cap(cap: Footprint, point: Point2D, clearance=0.0) -> bool:
    return all(lo + clearance - 1e-7 <= value <= lo + extent - clearance + 1e-7
               for lo, extent, value in zip(cap.corner, cap.size, point, strict=True))


def _arc_extrema(start: Point2D, end: Point2D, bulge: float) -> list[Point2D]:
    """Return the cardinal extrema on a signed bulge segment."""
    if abs(bulge) < 1e-12:
        return []
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    if not length:
        raise ValueError("Curved segment endpoints must be distinct")
    offset = length * (1 / bulge - bulge) / 4
    cx = (start[0] + end[0]) / 2 - dy / length * offset
    cy = (start[1] + end[1]) / 2 + dx / length * offset
    radius = math.hypot(start[0] - cx, start[1] - cy)
    first = math.atan2(start[1] - cy, start[0] - cx)
    sweep = 4 * math.atan(bulge)
    sign = math.copysign(1, sweep)
    return [(cx + radius * math.cos(angle), cy + radius * math.sin(angle))
            for angle in (0, math.pi / 2, math.pi, 3 * math.pi / 2)
            if (sign * (angle - first)) % math.tau <= abs(sweep) + 1e-10]


def compose_pile_cap_plan(source: PileCapPlanInput) -> list[Operation]:
    """Compose typed CAD operations from dimensions and placements supplied by the engineer."""
    layers = dict.fromkeys([source.cap_layer, source.column_layer, source.pile_layer,
                            source.callout_layer, *(g.layer for g in source.groups)])
    operations = [{"id": f"L{i}", "type": "create_layer", "name": layer}
                  for i, layer in enumerate(layers, 1)]
    for label, footprint, layer in (
        ("cap", source.cap, source.cap_layer), ("column", source.column, source.column_layer)
    ):
        upper = tuple(a + b for a, b in zip(footprint.corner, footprint.size, strict=True))
        if not (label == "column" and isinstance(source, SectionMembers)) and not all(_within_cap(source.cap, point) for point in (footprint.corner, upper)):
            raise ValueError(f"{label} footprint extends beyond the approved cap")
        if label == "cap" and isinstance(source, SectionMembers) and source.slab:
            x,y = footprint.corner
            r,t = upper
            slab = source.slab
            lwing,rwing = x-slab.left_extension,r+slab.right_extension
            h = t-slab.thickness
            points = [(x,y),(r,y),(r,h),(rwing,h),(rwing,t),(lwing,t),(lwing,h),(x,h)]
            operations.append(dict(id=label,type="draw_polyline",layer=layer,points=points,closed=True))
            continue
        operations.append({"id": label, "type": "draw_rectangle", "layer": layer,
                           "corner1": footprint.corner, "corner2": upper})
    if isinstance(source, SectionMembers):
        for i, pile in enumerate(source.pile_sections, 1):
            upper = tuple(a+b for a,b in zip(pile.corner, pile.size))
            if source.show_pile_break:
                x,y = pile.corner
                r,t = upper
                operations.append(dict(id=f"pier{i}",type="draw_polyline",layer=source.pile_layer,
                                       points=[(x,t),(x,y),((x+r)/2,y),(r,y),(r,t)],
                                       bulges=[0,.5,-.5,0],closed=False))
                continue
            operations.append(dict(id=f"pier{i}", type="draw_rectangle", layer=source.pile_layer,
                                   corner1=pile.corner, corner2=upper))
    for index, pile in enumerate(source.piles, 1):
        if not _within_cap(source.cap, pile.center, pile.diameter / 2):
            raise ValueError(f"Pile {index} is outside the cap outline")
        operations.append({"id": f"pile{index}", "type": "draw_circle", "layer": source.pile_layer,
                           "center": pile.center, "radius": pile.diameter / 2})
    for group_index, group in enumerate(source.groups, 1):
        anchor_checks = list(group.path)
        length = len(group.path) if group.closed else len(group.path) - 1
        if group.bulges is not None:
            if len(group.bulges) != length:
                raise ValueError(f"Bar {group.mark} requires one bulge per segment")
            for index, bulge in enumerate(group.bulges):
                anchor_checks.extend(_arc_extrema(
                    group.path[index], group.path[(index + 1) % len(group.path)], bulge))
        if not all(_within_cap(source.cap, (x + n * group.step[0], y + n * group.step[1]),
                               source.cover + group.diameter / 2)
                   for x, y in anchor_checks for n in (0, group.count - 1)):
            raise ValueError(f"Bar {group.mark} exceeds the approved plan cover boundary")
        for index in range(group.count):
            operations.append({
                "id": f"bar{group_index}.{index + 1}", "type": "draw_polyline", "layer": group.layer,
                "points": [(x + index * group.step[0], y + index * group.step[1]) for x, y in group.path],
                "closed": group.closed, "bulges": group.bulges,
            })
        operations.append({"id": f"callout{group_index}", "type": "add_text",
                           "layer": source.callout_layer, "position": group.callout_at,
                           "text": group.callout, "height": source.callout_height})
    return OPERATIONS.validate_python(operations)
