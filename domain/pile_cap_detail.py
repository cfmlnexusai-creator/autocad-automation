"""Typed source and compiler for an annotated pile-cap reinforcement detail."""
from __future__ import annotations

from collections import Counter
from typing import Literal

from pydantic import Field, FiniteFloat, model_validator

from domain.pile_cap import (
    DraftingInput, OPERATIONS, Footprint, PileCapPlanInput, Point2D,
    SectionMembers, ReinforcementGroup, compose_pile_cap_plan,
)


class DraftLayer(DraftingInput):
    name: str
    color: int = Field(ge=1, le=255)
    linetype: Literal["Continuous", "Hidden", "Center"]


class LeaderCallout(DraftingInput):
    mark: str
    vertices: list[Point2D] = Field(min_length=2, max_length=16)


class DetailDimension(DraftingInput):
    kind: Literal["linear_horizontal", "linear_vertical", "aligned"]
    start: Point2D
    end: Point2D
    dim_line: Point2D

    @model_validator(mode="after")
    def valid_span(self):
        dx, dy = (b - a for a, b in zip(self.start, self.end, strict=True))
        if self.start == self.end:
            raise ValueError("Dimension span is zero")
        if self.kind == "linear_horizontal" and (dy or self.dim_line[1] == self.start[1]):
            raise ValueError("Horizontal dimension needs horizontal endpoints and a Y offset")
        if self.kind == "linear_vertical" and (dx or self.dim_line[0] == self.start[0]):
            raise ValueError("Vertical dimension needs vertical endpoints and an X offset")
        return self


class SectionMarker(DraftingInput):
    text: str
    start: Point2D
    end: Point2D
    radius: FiniteFloat = Field(gt=0)


class DetailView(DraftingInput):
    automatic_leader_routing: bool = False
    side: Literal["top", "bottom", "plan", "section"]
    origin: Point2D
    heading: str
    heading_at: Point2D
    members: SectionMembers | PileCapPlanInput
    cover_layer: str
    dimension_layer: str
    dimension_height: FiniteFloat = Field(gt=0)
    marker_layer: str
    markers: list[SectionMarker]
    leaders: list[LeaderCallout]
    dimensions: list[DetailDimension] = Field(min_length=2)

    @model_validator(mode="after")
    def complete_callouts(self):
        if (self.side == "section") != isinstance(self.members, SectionMembers):
            raise ValueError("Section views require pile projections; plan views require pile footprints")
        marks = Counter(group.mark for group in self.members.groups)
        if Counter(leader.mark for leader in self.leaders) != marks or any(n > 1 for n in marks.values()):
            raise ValueError("Provide one leader for each unique mark in the view")
        groups = {group.mark: group for group in self.members.groups}
        for leader in self.leaders:
            if leader.vertices[0] not in groups[leader.mark].path:
                raise ValueError(f"Leader {leader.mark} does not start on its approved path")
        if self.automatic_leader_routing:
            from domain.leader_routing import route_leaders
            route_leaders(self)
        return self


class BarDiagram(DraftingInput):
    mark: str
    origin: Point2D
    scale: FiniteFloat = Field(gt=0)
    label: str
    label_at: Point2D


class SheetNote(DraftingInput):
    text: str
    position: Point2D
    height: FiniteFloat = Field(gt=0)


class PileCapDetailInput(DraftingInput):
    format: Literal["pile-cap-detail/1", "pile-cap-view/1"]
    status: Literal["SYNTHETIC DEMONSTRATION - NOT FOR CONSTRUCTION"]
    layers: list[DraftLayer] = Field(min_length=1, max_length=30)
    views: list[DetailView] = Field(min_length=1, max_length=2)
    diagrams: list[BarDiagram] = Field(min_length=1, max_length=50)
    diagrams_layer: str
    notes: list[SheetNote] = Field(min_length=1)
    notes_layer: str

    @model_validator(mode="after")
    def complete_sheet(self):
        if self.format == "pile-cap-view/1" and (len(self.views) != 1 or self.views[0].side not in {"plan","section"}):
            raise ValueError("A single-view detail requires one plan or section")
        if self.format == "pile-cap-detail/1" and {view.side for view in self.views} != {"top", "bottom"}:
            raise ValueError("Exactly one top view and one bottom view are required")
        marks = [group.mark for view in self.views for group in view.members.groups]
        if sorted(diagram.mark for diagram in self.diagrams) != sorted(marks) or len(marks) != len(set(marks)):
            raise ValueError("Provide one diagram per unique bar mark")
        if sum(note.text == self.status for note in self.notes) != 1:
            raise ValueError("Provide the exact demonstration status as a drawing note")
        if len({layer.name.casefold() for layer in self.layers}) != len(self.layers):
            raise ValueError("Layer names must be unique")
        return self


def _translate(p, origin):
    return (p[0] + origin[0], p[1] + origin[1])


def expected_entity_count(source: PileCapDetailInput) -> int:
    """Count the authored objects independently of patch or plan expansion."""
    per_view = sum(
        4  # cap, column, cover, heading
        + len(getattr(view.members,"pile_sections", [])) + len(view.members.piles)
        + sum(group.count + 1 for group in view.members.groups)
        + len(view.leaders) + len(view.dimensions) + 5 * len(view.markers)
        for view in source.views
    )
    return per_view + 2 * len(source.diagrams) + len(source.notes)


def compile_pile_cap_detail(source: PileCapDetailInput):
    """Compute the authored sheet without coordinates supplied by the planner."""
    out = [dict(id=f"L{i}", type="create_layer", **layer.model_dump())
           for i, layer in enumerate(source.layers, 1)]
    groups: dict[str, ReinforcementGroup] = {}
    for view in source.views:
        origin = view.origin

        def place(identifier, operation_type, layer, **kwargs):
            out.append(dict(id=f"{view.side}.{identifier}", type=operation_type, layer=layer, **kwargs))

        for operation in compose_pile_cap_plan(view.members):
            if operation.type == "create_layer":
                continue
            data = operation.model_dump(exclude={"id", "type", "layer"})
            for key in ("position", "center", "corner1", "corner2"):
                if key in data:
                    data[key] = _translate(data[key], origin)
            if "points" in data:
                data["points"] = [_translate(p, origin) for p in data["points"]]
            if operation.type == "add_text":
                data["justify"] = "left"
            place(operation.id, operation.type, operation.layer, **data)
        groups.update((group.mark, group) for group in view.members.groups)
        cap = view.members.cap
        cover = view.members.cover
        place("cover", "draw_rectangle", view.cover_layer,
              corner1=_translate(tuple(v + cover for v in cap.corner), origin),
              corner2=_translate(tuple(v + s - cover for v, s in zip(cap.corner, cap.size)), origin))
        place("heading", "add_text", source.notes_layer, text=view.heading,
              position=_translate(view.heading_at, origin), height=view.members.callout_height)
        for i, lead in enumerate(view.leaders, 1):
            place(f"leader{i}", "add_leader", view.members.callout_layer,
                  points=[_translate(p, origin) for p in lead.vertices])
        for i, dim in enumerate(view.dimensions, 1):
            place(f"dim{i}", "add_dimension", view.dimension_layer, kind=dim.kind,
                  start=_translate(dim.start, origin), end=_translate(dim.end, origin),
                  dim_line=_translate(dim.dim_line, origin), text_height=view.dimension_height)
        for i, marker in enumerate(view.markers, 1):
            a, b = _translate(marker.start, origin), _translate(marker.end, origin)
            place(f"section{i}", "draw_line", view.marker_layer, start=a, end=b)
            for suffix, point in (("a", a), ("b", b)):
                place(f"section{i}{suffix}", "draw_circle", view.marker_layer,
                      center=point, radius=marker.radius)
                place(f"section{i}{suffix}T", "add_text", view.marker_layer,
                      position=point, text=marker.text, height=view.members.callout_height)

    for i, diagram in enumerate(source.diagrams, 1):
        bar = groups[diagram.mark]
        x0 = min(point[0] for point in bar.path)
        y0 = min(point[1] for point in bar.path)
        out.append(dict(id=f"shape{i}", type="draw_polyline", layer=source.diagrams_layer,
                        points=[_translate(((x - x0) * diagram.scale, (y - y0) * diagram.scale),
                                           diagram.origin) for x, y in bar.path],
                        closed=bar.closed, bulges=bar.bulges))
        out.append(dict(id=f"shape{i}label", type="add_text", layer=source.notes_layer,
                        position=diagram.label_at, text=diagram.label,
                        height=source.views[0].members.callout_height, justify="left"))
    for i, note in enumerate(source.notes, 1):
        out.append(dict(id=f"note{i}", type="add_text", layer=source.notes_layer,
                        **note.model_dump()))
    layers = {layer.name for layer in source.layers}
    missing = {op["layer"] for op in out if "layer" in op} - layers
    if missing:
        raise ValueError(f"Missing layer definitions: {sorted(missing)}")
    return OPERATIONS.validate_python(out)
