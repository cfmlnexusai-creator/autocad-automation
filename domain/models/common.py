"""Shared primitive types used across every contract."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

PLAN_SCHEMA_VERSION = "2.0"
RESULT_SCHEMA_VERSION = "2.0"

Units = Literal["mm", "cm", "m", "in", "ft"]

#: Conversion into millimetres, the engine's internal unit.
UNIT_TO_MM: dict[str, float] = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "ft": 304.8}


def _check_point(value: list[float]) -> list[float]:
    if not 2 <= len(value) <= 3:
        raise ValueError("a point must have 2 or 3 ordinates")
    for v in value:
        if not math.isfinite(float(v)):
            raise ValueError("point ordinates must be finite numbers")
    return [float(v) for v in value[:2]] + ([float(value[2])] if len(value) == 3 else [0.0])


#: A 2D/3D point. Always normalised to [x, y, z].
Point = Annotated[list[float], AfterValidator(_check_point)]

Justify = Literal["left", "center", "right"]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class OperationSource(BaseModel):
    """Where an operation's numbers came from. Carried into the execution report."""

    model_config = ConfigDict(extra="forbid")

    #: "input_file" (straight from the client's data), "derived" (deterministic
    #: Python calculation), or "requirement" (stated in the user's prompt).
    kind: Literal["input_file", "derived", "requirement"]
    file: str | None = None
    sheet: str | None = None
    dataset: str | None = None
    rows: list[int] = Field(default_factory=list)
    method: str | None = Field(
        default=None, description="For derived values: which calculation produced them."
    )
    note: str | None = None
