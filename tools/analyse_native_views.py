"""Ask what the client's native DWG can and cannot establish for the view samples.

The 22 drawing-view samples each report the same three gaps: exact model-space
coordinates and bar placement, verified view-specific bar mark assignments with
local dimensions and bends, and native DWG entities and block definitions. The
third is a straight extraction. The first two are only recoverable if the native
geometry can be attributed to a view and a scale can be established from
evidence rather than assumed.

This reads a read-only export produced by ``main.py inspect-dwg`` and reports,
per candidate view region, what is actually present. It states what it found and
what it could not attribute; it never fills a gap with an assumption.

    python main.py inspect-dwg --input <client.dwg> --output export.json
    python tools/analyse_native_views.py export.json [--inputs sample-inputs/inputs]

Nothing here writes an enriched input. Recovery is a separate, explicit step
once the evidence below justifies it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

#: INSUNITS codes. 0 means the drawing declares no units at all, so millimetres
#: cannot be inferred from the file -- only from dimension evidence.
INSUNITS = {0: "unitless", 1: "inches", 2: "feet", 4: "mm", 5: "cm", 6: "m"}

MEMBERS = ("PC1", "PC2", "PC3", "PC4", "PC5", "PC6", "PC7")
#: A bar mark in these drawings is a bare one- or two-digit number, optionally
#: zero padded, sometimes with a designation suffix.
BAR_MARK = re.compile(r"^\(?\s*(\d{1,3})\s*\)?$")


def points_of(entity: dict) -> list[tuple[float, float]]:
    geometry = entity.get("geometry") or {}
    found: list[tuple[float, float]] = []
    for key in ("StartPoint", "EndPoint", "Center", "InsertionPoint",
                "TextAlignmentPoint", "TextPosition", "ExtLine1Point", "ExtLine2Point"):
        value = geometry.get(key)
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            found.append((float(value[0]), float(value[1])))
    coordinates = geometry.get("Coordinates") or []
    stride = 3 if entity.get("type") in ("AcDb2dPolyline", "AcDb3dPolyline") else 2
    for index in range(0, len(coordinates) - stride + 1, stride):
        found.append((float(coordinates[index]), float(coordinates[index + 1])))
    return found


def extent(entities: list[dict]) -> dict | None:
    xs: list[float] = []
    ys: list[float] = []
    for entity in entities:
        for x, y in points_of(entity):
            xs.append(x)
            ys.append(y)
    if not xs:
        return None
    return {"x": [min(xs), max(xs)], "y": [min(ys), max(ys)],
            "width": max(xs) - min(xs), "height": max(ys) - min(ys)}


def text_of(entity: dict) -> str:
    return str((entity.get("geometry") or {}).get("TextString") or "").strip()


def analyse(export: dict, inputs: Path) -> dict:
    model = export["model_space"]
    texts = [e for e in model if e.get("type") in ("AcDbText", "AcDbMText")]
    dimensions = [e for e in model if str(e.get("type", "")).endswith("Dimension")]
    blocks = [e for e in model if e.get("type") == "AcDbBlockReference"]

    units_code = export.get("insunits")
    report: dict = {
        "source": export.get("source"),
        "insunits": units_code,
        "declared_units": INSUNITS.get(units_code, f"code {units_code}"),
        "model_space_entities": len(model),
        "paper_space_entities": {k: len(v) for k, v in (export.get("paper_space") or {}).items()},
        "entity_types": dict(Counter(e.get("type") for e in model).most_common()),
        "layers_in_use": dict(Counter(e.get("layer") for e in model).most_common()),
        "declared_layers": export.get("layers", []),
        "block_definitions": len(export.get("block_definitions") or {}),
        "block_references": dict(Counter(
            (e.get("geometry") or {}).get("EffectiveName")
            or (e.get("geometry") or {}).get("Name") for e in blocks).most_common(20)),
        "external_references": export.get("external_references", []),
        "model_extent": extent(model),
        "text_entities": len(texts),
        "dimension_entities": len(dimensions),
        "unsupported_entity_types": export.get("unsupported_entity_types", {}),
    }

    # --- scale evidence ------------------------------------------------- #
    # A dimension's Measurement is the distance the drawing actually spans; its
    # TextOverride is what the sheet shows. Where the two agree, the model is
    # drawn 1:1 in the units the text implies. That is the only trustworthy way
    # to establish scale when the file declares no units.
    evidence: list[dict] = []
    for entity in dimensions:
        geometry = entity.get("geometry") or {}
        measured = geometry.get("Measurement")
        override = geometry.get("TextOverride")
        if not isinstance(measured, (int, float)):
            continue
        shown = None
        if isinstance(override, str) and override.strip():
            match = re.search(r"-?\d+(?:\.\d+)?", override.replace(",", ""))
            if match:
                shown = float(match.group())
        evidence.append({"measurement": float(measured), "text_override": override,
                         "shown_value": shown, "layer": entity.get("layer")})
    agreeing = [item for item in evidence
                if item["shown_value"] is not None
                and abs(item["shown_value"] - item["measurement"]) <= 0.5]
    disagreeing = [item for item in evidence
                   if item["shown_value"] is not None and item not in agreeing]
    report["scale_evidence"] = {
        "dimensions_with_measurement": len(evidence),
        "dimensions_with_readable_override": sum(
            1 for item in evidence if item["shown_value"] is not None),
        "override_matches_measurement": len(agreeing),
        "override_differs_from_measurement": len(disagreeing),
        "samples": evidence[:10],
        "conclusion": (
            "model space is drawn 1:1 in the units the dimension text implies"
            if agreeing and not disagreeing else
            "scale is NOT established by dimension evidence; it must be confirmed"
        ),
    }

    # --- candidate view regions ----------------------------------------- #
    # A member label in model space is a candidate anchor for the view that
    # belongs to that member. Proximity is a hypothesis, not an assignment.
    labels: dict[str, list[dict]] = defaultdict(list)
    for entity in texts:
        value = text_of(entity).upper()
        for member in MEMBERS:
            if member in value:
                position = points_of(entity)
                labels[member].append({
                    "text": text_of(entity)[:80],
                    "position": list(position[0]) if position else None,
                    "layer": entity.get("layer"),
                    "handle": entity.get("handle"),
                })
    report["member_labels"] = {
        member: {"count": len(found), "examples": found[:4]}
        for member, found in sorted(labels.items())
    }

    bar_marks = [text_of(e) for e in texts if BAR_MARK.match(text_of(e))]
    report["bar_mark_candidates"] = {
        "count": len(bar_marks),
        "distinct": len(set(bar_marks)),
        "with_leading_zero": sorted({m for m in bar_marks if m.lstrip("(").startswith("0")})[:20],
        "sample": sorted(set(bar_marks))[:25],
    }

    # --- what the view samples still need ------------------------------- #
    gaps: dict[str, list[str]] = defaultdict(list)
    for path in sorted(inputs.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if "bars" in data:
            continue
        for statement in data.get("missing_information") or []:
            gaps[statement].append(path.stem)
    report["view_sample_gaps"] = {
        statement: {"views": len(views), "examples": views[:4]}
        for statement, views in gaps.items()
    }

    recoverable: dict[str, str] = {}
    for statement in gaps:
        lowered = statement.lower()
        if "native dwg entities" in lowered:
            recoverable[statement] = (
                f"RECOVERABLE: the export holds {len(model)} model-space entities, "
                f"{len(export.get('block_definitions') or {})} block definition(s) and "
                f"{len(export.get('layers', []))} layer(s)."
            )
        elif "model-space coordinates" in lowered:
            recoverable[statement] = (
                "DEPENDS ON SCALE AND ATTRIBUTION: coordinates exist, but they are only "
                "engineering coordinates once the scale is established and each entity is "
                "attributed to a view. See scale_evidence and member_labels."
            )
        else:
            recoverable[statement] = (
                "NOT RECOVERABLE BY EXTRACTION: assigning a bar mark to a bar run, and "
                "reading bend dimensions, is an engineering interpretation of the drawing, "
                "not a property recorded in it. This needs client confirmation."
            )
    report["recovery_assessment"] = recoverable
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path, help="JSON written by main.py inspect-dwg")
    parser.add_argument("--inputs", type=Path, default=ROOT / "sample-inputs" / "inputs")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    export = json.loads(args.export.read_text(encoding="utf-8"))
    report = analyse(export, args.inputs)
    text = json.dumps(report, indent=2, default=str)
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"wrote {args.output}")
    summary = {key: report[key] for key in (
        "declared_units", "model_space_entities", "text_entities",
        "dimension_entities", "block_definitions", "model_extent")}
    print(json.dumps(summary, indent=2, default=str))
    print("\nscale:", report["scale_evidence"]["conclusion"])
    print("member labels:", {k: v["count"] for k, v in report["member_labels"].items()})
    print("bar mark candidates:", report["bar_mark_candidates"]["count"],
          "distinct", report["bar_mark_candidates"]["distinct"])
    print("\nrecovery assessment:")
    for statement, verdict in report["recovery_assessment"].items():
        print(f"  - {statement}\n      {verdict}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
