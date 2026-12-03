"""Check that the values a requirement states are realised in the drawing.

Every other verification stage compares the drawing with the approved plan, or
counts the entities a requirement produced. None of them reads the numbers in
the requirement itself. A live bearing-plate job passed plan validation, nine
of nine requirements, an entity readback and a reopened comparison while
drawing one bolt hole where the requirement said eight, and a hexagonal boss
60 across the flats where it said 90. Both requirements had a coverage rule,
and both rules passed: something was drawn, and it matched the plan.

So this stage takes the requirement text as the acceptance contract it is
declared to be, extracts the quantities stated in it, and requires each one to
appear in the geometry of the operations that claim that requirement -- either
directly, or as a quantity derived from it: a diameter from a radius, a side
length from a polyline, an overall size from the extents, a count from the
number of entities drawn.

It is deliberately conservative about what counts as a stated quantity. A
number inside an identifier (``ANSI31``, ``BP-12``), a ratio (``1:5``) and
anything below two are ignored, because a false failure on a correct drawing
would be a reason to switch the check off.
"""

from __future__ import annotations

import math
import re
from typing import Any

#: A quantity stated in prose: a bare number, optionally followed by a unit.
#: The guards either side keep identifiers and ratios out -- "ANSI31" states no
#: dimension, and "1:5" is a scale rather than two lengths.
_QUANTITY = re.compile(
    r"(?<![A-Za-z0-9.:\-/])"          # not inside an identifier, ratio or date
    r"(\d+(?:\.\d+)?)"
    r"(?:\s*(?:mm|cm|m|in|ft|deg|degrees|degree|nr|no|off)\b)?"
    # A following full stop ends the sentence unless a digit follows it, in
    # which case the number was only the leading part of a longer one.
    r"(?![A-Za-z0-9:\-/])(?!\.\d)",
    re.IGNORECASE,
)

#: Below this, a number in prose is far more often an index, a count of views
#: or part of a phrase than a dimension worth checking.
MIN_QUANTITY = 2.0

#: A stated quantity is realised when it matches to within the greater of this
#: absolute tolerance and a relative one. Requirement text carries rounded
#: values, so an exact comparison would fail on a correctly drawn 106.07.
ABSOLUTE_TOLERANCE = 0.051
RELATIVE_TOLERANCE = 1e-4


def stated_quantities(text: str) -> list[float]:
    """The distinct quantities a requirement states, largest first."""
    found: list[float] = []
    for match in _QUANTITY.finditer(text or ""):
        value = float(match.group(1))
        if value >= MIN_QUANTITY and not any(_close(value, seen) for seen in found):
            found.append(value)
    return sorted(found, reverse=True)


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(ABSOLUTE_TOLERANCE, abs(b) * RELATIVE_TOLERANCE)


def _bulge_sweep(bulge: float) -> float:
    """Degrees of arc a polyline bulge represents. 1.0 is a semicircle."""
    return math.degrees(4.0 * math.atan(abs(float(bulge))))


def _numbers_in(value: Any) -> list[float]:
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, (list, tuple)):
        return [n for item in value for n in _numbers_in(item)]
    if isinstance(value, dict):
        return [n for item in value.values() for n in _numbers_in(item)]
    return []


def realised_quantities(primitives: list) -> dict[float, str]:
    """Every quantity the drawn geometry expresses, and how.

    More than the parameters: a requirement states a diameter where the
    operation carries a radius, an overall size where the operation carries two
    corners, a centre where the geometry carries vertices, and a count where
    the operation carries one entity per record. Each is derived here so a
    correctly drawn requirement is recognised, and each records what it was
    read from, so a finding can say which reading matched rather than only
    that something did.
    """
    values: dict[float, str] = {}

    def note(value: float, how: str) -> None:
        if math.isfinite(value):
            values.setdefault(round(abs(value), 9), how)

    per_operation: dict[str, int] = {}
    for primitive in primitives:
        params = primitive.params or {}
        where = primitive.plan_operation_id
        per_operation[where] = per_operation.get(where, 0) + 1

        for number in _numbers_in(params):
            note(number, f"a parameter of {where}")
        for number in _numbers_in(primitive.derivation or {}):
            note(number, f"a recorded derivation of {where}")

        if "radius" in params:
            note(float(params["radius"]) * 2.0, f"the diameter of {where}")

        points = [p for p in (params.get("points") or []) if len(p) >= 2]
        if len(points) >= 2:
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            note(max(xs) - min(xs), f"the width of {where}")
            note(max(ys) - min(ys), f"the height of {where}")
            # The centre of a shape is stated far more often than it is drawn:
            # no vertex of a hexagon sits at its centre.
            note(sum(xs) / len(xs), f"the centre X of {where}")
            note(sum(ys) / len(ys), f"the centre Y of {where}")
            note((max(xs) + min(xs)) / 2.0, f"the mid X of {where}")
            note((max(ys) + min(ys)) / 2.0, f"the mid Y of {where}")
            closing = points + [points[0]] if params.get("closed") else points
            for first, second in zip(closing, closing[1:]):
                note(math.dist(first[:2], second[:2]), f"a side length of {where}")
            note(math.dist(points[0][:2], points[len(points) // 2][:2]),
                 f"a diagonal of {where}")

        # A polar array is stated by the circle its copies sit on -- "the pitch
        # circle diameter 220" -- and that circle is nowhere in the parameters
        # of any one copy. It is the distance from the array centre to the copy.
        placement = (primitive.derivation or {}).get("placement") or {}
        anchor = placement.get("center")
        here = params.get("center") or params.get("position")
        if anchor and here and len(anchor) >= 2 and len(here) >= 2:
            pitch_radius = math.dist(anchor[:2], here[:2])
            if pitch_radius:
                note(pitch_radius, f"the pitch radius of {where}")
                note(pitch_radius * 2.0, f"the pitch circle diameter of {where}")

        for bulge in params.get("bulges") or []:
            if float(bulge):
                note(_bulge_sweep(bulge), f"an arc sweep of {where}")

        if {"start", "end"} <= set(params):
            note(math.dist(params["start"][:2], params["end"][:2]),
                 f"the measured length of {where}")
            note((params["start"][0] + params["end"][0]) / 2.0, f"the mid X of {where}")
            note((params["start"][1] + params["end"][1]) / 2.0, f"the mid Y of {where}")

        if {"start_angle", "end_angle"} <= set(params):
            note(abs(float(params["end_angle"]) - float(params["start_angle"])) % 360.0,
                 f"the included angle of {where}")

    for where, count in per_operation.items():
        note(float(count), f"the number of entities {where} draws")
    return values


def check_stated_values(plan, program) -> list[dict]:
    """Findings for every mandatory requirement whose stated values are missing.

    Only the operations that claim a requirement are considered, so a value
    realised elsewhere in the drawing cannot stand in for one that is missing
    where it was asked for.
    """
    claims: dict[str, set[str]] = {}
    for operation in plan.operations:
        for requirement_id in operation.satisfies:
            claims.setdefault(requirement_id, set()).add(operation.id)

    findings: list[dict] = []
    for requirement in plan.requirements:
        if not getattr(requirement, "mandatory", True):
            continue
        stated = stated_quantities(requirement.text)
        if not stated:
            continue
        operation_ids = claims.get(requirement.id, set())
        owned = [p for p in program.primitives if p.plan_operation_id in operation_ids]
        if not owned:
            # Nothing claims it. That is the coverage stage's finding to make,
            # not this one's, and reporting it twice would read as two faults.
            continue
        realised = realised_quantities(owned)
        matched: dict[str, str] = {}
        missing: list[float] = []
        for value in stated:
            evidence = next(
                (how for actual, how in realised.items() if _close(value, actual)), None
            )
            if evidence is None:
                missing.append(value)
            else:
                matched[f"{value:g}"] = evidence
        if missing:
            findings.append({
                "requirement_id": requirement.id,
                "text": requirement.text,
                "stated": stated,
                "missing": missing,
                "matched": matched,
                "operation_ids": sorted(operation_ids),
                "note": (
                    "The requirement states "
                    + ", ".join(f"{value:g}" for value in missing)
                    + " and no geometry drawn for it expresses that, directly or "
                      "as a diameter, a centre, a side length, an overall size, an "
                      "included angle, an arc sweep or a count. Either the geometry "
                      "is wrong, or the requirement states a value it was never "
                      "meant to put in the drawing."
                ),
            })
    return findings
