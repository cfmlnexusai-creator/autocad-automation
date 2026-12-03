"""The execution program -- a plan expanded into primitive CAD operations.

Expansion happens in Python: every ``*_from_data`` operation is unrolled over
the normalised dataset using the client's own values. AutoLISP therefore only
ever sees primitives with explicit numbers, and verification can compare every
created entity against the primitive that asked for it.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PrimitiveKind = Literal[
    "create_layer",
    "draw_line",
    "draw_polyline",
    "draw_rectangle",
    "draw_circle",
    "draw_arc",
    "add_text",
    "add_dimension",
    "add_leader",
]

#: Entities each primitive is expected to create in the drawing.
ENTITIES_PER_PRIMITIVE: dict[str, int] = {
    "create_layer": 0,
    "draw_line": 1,
    "draw_polyline": 1,
    "draw_rectangle": 1,
    "draw_circle": 1,
    "draw_arc": 1,
    "add_text": 1,
    "add_dimension": 1,
    "add_leader": 1,
}

#: DXF entity type each primitive must produce, checked after execution.
EXPECTED_ENTITY_TYPE: dict[str, str] = {
    "draw_line": "LINE",
    "draw_polyline": "LWPOLYLINE",
    "draw_rectangle": "LWPOLYLINE",
    "draw_circle": "CIRCLE",
    "draw_arc": "ARC",
    "add_text": "TEXT",
    "add_dimension": "DIMENSION",
    "add_leader": "LEADER",
}


class PrimitiveOp(BaseModel):
    """One AutoLISP call."""

    model_config = ConfigDict(extra="forbid")

    id: str
    plan_operation_id: str
    kind: PrimitiveKind
    layer: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    #: Row of the source dataset this primitive came from, when applicable.
    source_row: int | None = None
    #: How the numbers were arrived at: which dataset and fields were read, and
    #: what calculation turned them into geometry. Kept so any coordinate in the
    #: finished drawing can be traced back to a source cell.
    derivation: dict[str, Any] | None = None


class ExecutionProgram(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    plan_hash: str
    units: str
    primitives: list[PrimitiveOp]

    @property
    def expected_entities(self) -> int:
        return sum(ENTITIES_PER_PRIMITIVE.get(p.kind, 0) for p in self.primitives)

    def expected_layer_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for p in self.primitives:
            if p.kind == "create_layer":
                counts.setdefault(str(p.params.get("name", "")), 0)
            elif p.layer:
                counts[p.layer] = counts.get(p.layer, 0) + ENTITIES_PER_PRIMITIVE.get(p.kind, 0)
        return counts
