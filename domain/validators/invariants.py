"""Capability invariants: requirements the engine proves about itself.

Some things the user asks for are not countable entities and are not table
*content* -- they are properties of how a data-driven operation behaves.
"Preserve all source values exactly, including leading zeros" is the clearest
example. It cannot be expressed as a coverage count, and it is not part of a
table's requested shape; it is an *invariant* of any operation that draws from a
normalised dataset.

Before this module existed such a requirement could not be satisfied by any
plan the AI could write. It had no typed rule, so the arithmetic pass had
nothing to count; and a requirement without a typed rule claimed by a table
operation was rejected outright. The planner was asked to fix something no
plan could fix, and the correction loop burned requests on rejected revisions.

The fix is not to trust the AI's ``satisfies`` array, and not to wave the
requirement through. It is to verify the invariant directly:

    operation type -> dataset identity -> source record identity ->
    source field identity -> expanded primitive -> expected value ->
    actual value

Every verdict here carries that chain as evidence. An invariant with no
operation able to establish it is reported missing, never satisfied. Nothing in
this module knows what a bar schedule is.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Literal

from domain.models import DATA_DRIVEN_OPERATIONS, NormalizedDataset

InvariantKind = Literal[
    "source_value_preservation",
    "source_order_preserved",
    "record_coverage",
    "no_duplicate_records",
    "no_fabricated_values",
    "text_fits_cell",
]

#: What each invariant means, and which operation types can establish it.
#: Adding a data-driven capability means adding it to ``providers`` -- the
#: verification logic itself stays generic.
#: ``when_absent`` is the verdict when the plan contains no operation that
#: could establish the invariant. For most it is ``missing``: a drawing that is
#: not data-driven cannot have preserved source values or covered every record.
#: For a cell-bound invariant it is ``unverifiable`` instead -- free-standing
#: text has no cell to overflow, so the assertion does not apply rather than
#: being violated, and judgement is the honest answer.
INVARIANTS: dict[str, dict[str, Any]] = {
    "source_value_preservation": {
        "description": (
            "Every value drawn from a dataset is identical to the source cell it "
            "came from: text keeps its exact characters including leading zeros, "
            "and numbers keep their exact value."
        ),
        "providers": sorted(DATA_DRIVEN_OPERATIONS - {"draw_grid_from_data"}),
        "when_absent": "missing",
    },
    "source_order_preserved": {
        "description": (
            "Records appear in the drawing in the order the source file lists "
            "them; nothing was sorted, grouped or re-sequenced on the way."
        ),
        "providers": sorted(DATA_DRIVEN_OPERATIONS - {"draw_grid_from_data"}),
        "when_absent": "unverifiable",
    },
    "record_coverage": {
        "description": "Every source record of the dataset appears in the drawing.",
        "providers": sorted(DATA_DRIVEN_OPERATIONS - {"draw_grid_from_data"}),
        "when_absent": "missing",
    },
    "no_duplicate_records": {
        "description": "No source record is drawn more than once.",
        "providers": sorted(DATA_DRIVEN_OPERATIONS - {"draw_grid_from_data"}),
        "when_absent": "unverifiable",
    },
    "no_fabricated_values": {
        "description": (
            "Every data-driven value traces back to a source cell; no value was "
            "inferred, defaulted or invented."
        ),
        "providers": sorted(DATA_DRIVEN_OPERATIONS - {"draw_grid_from_data"}),
        "when_absent": "missing",
    },
    "text_fits_cell": {
        "description": "No data-driven text overflows the space allotted to it.",
        "providers": ["draw_table_from_data"],
        "when_absent": "unverifiable",
    },
}

#: Phrases that identify an invariant in a requirement written in prose. Used
#: only when the requirement carries no typed rule and the planner did not name
#: the invariant itself, so a typed rule always wins.
_PHRASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "source_value_preservation",
        ("leading zero", "preserve all source value", "preserve source value",
         "preserve the source value", "source values exactly", "values exactly",
         "exactly as in the source", "verbatim", "unchanged from the source",
         "preserve all values", "without altering", "no rounding"),
    ),
    (
        "no_fabricated_values",
        ("do not infer", "do not invent", "do not fabricate", "no fabricated",
         "not invent", "without inventing", "do not assume missing",
         "no invented", "do not guess", "or inferred", "nor inferred",
         "not inferred", "no inferred", "do not draw or infer"),
    ),
    (
        "no_duplicate_records",
        ("no duplicate", "without duplicate", "no repeated record"),
    ),
    (
        "source_order_preserved",
        ("in source order", "in the source order", "in the same order",
         "in the original order", "in schedule order", "preserve the order",
         "preserving the order", "keep the order", "source values in order",
         "values in order", "in input order", "in file order"),
    ),
    (
        "text_fits_cell",
        ("text must fit", "text fits", "no text overflow", "without overflow",
         "legible", "readable text", "text readability", "within its cell",
         "clear column heading", "clear heading", "column headings",
         "readable heading"),
    ),
    (
        "record_coverage",
        ("no missing record", "every record", "all records", "all source record",
         "every source record", "no record is omitted", "without omitting",
         "one row per record", "a row per record", "one row for each record",
         "one row per source record"),
    ),
)


def classify_invariants(text: str) -> list[str]:
    """Every invariant a prose requirement asserts.

    A requirement often states more than one thing -- "one row per record with
    clear column headings and no bent bar shapes drawn or inferred" asserts
    three. Each is separately provable, so each is returned and each must hold.

    Deterministic and deliberately conservative: an unrecognised requirement
    returns an empty list and keeps its existing verification path rather than
    being quietly claimed by an invariant it does not mean.
    """
    lowered = " ".join((text or "").lower().split())
    return [kind for kind, phrases in _PHRASES
            if any(phrase in lowered for phrase in phrases)]


def classify_invariant(text: str) -> str | None:
    """The first invariant a requirement asserts, or None."""
    found = classify_invariants(text)
    return found[0] if found else None


def displayed_field(derivation: dict) -> str | None:
    """The dataset field whose value a primitive puts on the drawing.

    A table cell records it as ``field``; ``add_texts_from_data`` records its
    roles in a ``fields`` map, where ``text`` is the one that is displayed. The
    coordinate roles place the text, they are not values the reader sees, and
    they are checked by the geometry readback instead.
    """
    field = derivation.get("field")
    if field:
        return str(field)
    roles = derivation.get("fields")
    if isinstance(roles, dict) and roles.get("text"):
        return str(roles["text"])
    return None


def identity_source_field(dataset: NormalizedDataset, field: str) -> str:
    """Resolve aliases created by numeric operations that leave values unchanged."""
    identities = {"add": 0, "subtract": 0, "multiply": 1, "divide": 1}
    for step in reversed(dataset.transformations):
        if step.get("output") != field:
            continue
        if step.get("type") != "calculate" or identities.get(step.get("operator")) != step.get("value"):
            break
        field = step["field"]
    return field


def _raw_cell(dataset: NormalizedDataset, source_row: int | None, field: str | None):
    """The untouched source cell behind one drawn value, if provenance allows."""
    if source_row is None or field is None:
        return None, False
    raw_row = dataset.raw_by_source_row.get(int(source_row))
    if raw_row is None or field not in raw_row:
        return None, False
    return raw_row[field], True


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(str(value).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


def _preservation_verdict(raw: Any, drawn: str, scale: float) -> tuple[bool, str]:
    """Is ``drawn`` the same value as the source cell ``raw``?

    A text cell must match character for character, which is what keeps ``"04"``
    from becoming ``"4"``. A numeric cell must match in value, because the same
    number has several faithful spellings (``20`` and ``20.0``) and the display
    format is a presentation choice, not a change of data. A deliberate unit
    conversion is a change of value and is reported as one.
    """
    if scale != 1.0:
        return False, f"a deterministic unit conversion of x{scale:g} was applied"
    if isinstance(raw, str):
        return (raw.strip() == drawn), "exact text comparison"
    if raw is None:
        return (drawn == ""), "empty source cell"
    if isinstance(raw, bool):
        return (drawn == ("true" if raw else "false")), "boolean comparison"
    number = _as_float(drawn)
    raw_number = _as_float(raw)
    if number is None or raw_number is None:
        return (str(raw).strip() == drawn), "exact text comparison"
    return (number == raw_number), "exact numeric comparison"


#: Dataset transformations that turn record sequence into geometry, so the
#: order of the records becomes visible in the drawing.
SEQUENCE_TRANSFORMS = {"index", "grid"}


def order_is_visible(op, dataset) -> bool:
    """Can the reader tell what order the records were drawn in?

    In a table, yes: record order is row order. For geometry placed at
    coordinates read from the data, no -- a rectangle sits where its own x and
    y say, whatever order the records were processed in. Reporting a reordering
    there would be reporting something nobody can see, and would block drawings
    that are entirely correct.

    The exception is a dataset whose positions were derived from the record
    sequence by an ``index`` or ``grid`` transformation. There the order *is*
    the geometry.
    """
    if op.type == "draw_table_from_data":
        return True
    return any(step.get("type") in SEQUENCE_TRANSFORMS
               for step in (dataset.transformations or ()))


def drawn_order(primitives) -> list[int]:
    """Source rows in the order the drawing presents them.

    A table orders its rows by ``row_index``; any other data-driven operation
    emits one primitive per record in expansion order. Either way the sequence
    of source rows is what the reader sees.
    """
    seen: dict[int, int] = {}
    for position, primitive in enumerate(primitives):
        origin = primitive.derivation or {}
        source_row = origin.get("source_row")
        if source_row is None:
            continue
        key = origin.get("row_index")
        rank = position if key is None else key
        seen.setdefault(int(source_row), rank)
    return [row for row, _ in sorted(seen.items(), key=lambda item: item[1])]


def _data_driven_operations(plan, kind: str):
    providers = set(INVARIANTS[kind]["providers"])
    return [op for op in plan.operations if op.type in providers]


def verify_invariant(
    kind: str,
    plan,
    program,
    datasets: dict[str, NormalizedDataset],
    tables: list[dict] | None = None,
) -> dict[str, Any]:
    """Check one invariant against the expanded program and the source data.

    Returns a verdict dict with ``status`` in ``satisfied`` / ``missing`` /
    ``unverifiable``, the operations that established it, and the provenance
    chain behind every value checked.
    """
    if kind not in INVARIANTS:
        return {"invariant": kind, "status": "unverifiable", "operation_ids": [],
                "checked": 0,
                "evidence": [f"{kind!r} is not a known capability invariant"], "findings": []}

    operations = _data_driven_operations(plan, kind)
    if not operations:
        absent = INVARIANTS[kind].get("when_absent", "missing")
        reason = (
            "so the assertion has nothing to apply to and needs judgement"
            if absent == "unverifiable"
            else "so the drawing cannot establish it"
        )
        return {
            "invariant": kind,
            "status": absent,
            "operation_ids": [],
            "checked": 0,
            "findings": [],
            "evidence": [
                f"No operation in the plan can establish {kind!r}. It is an invariant of "
                f"{', '.join(INVARIANTS[kind]['providers'])}, the plan contains none, {reason}."
            ],
        }

    by_operation: dict[str, list] = defaultdict(list)
    for primitive in program.primitives:
        by_operation[primitive.plan_operation_id].append(primitive)

    findings: list[dict[str, Any]] = []
    evidence: list[str] = []
    table_overflow = {
        finding["operation_id"]: finding.get("overflow") or []
        for finding in (tables or [])
    }

    for op in operations:
        dataset = datasets.get(getattr(op, "dataset", None))
        if dataset is None:
            evidence.append(f"{op.id} ({op.type}): dataset {getattr(op, 'dataset', None)!r} "
                            "is not available, so its source data cannot be checked")
            findings.append({"operation_id": op.id, "operation_type": op.type, "passed": False})
            continue

        primitives = [p for p in by_operation.get(op.id, [])
                      if (p.derivation or {}).get("dataset") == dataset.name]
        finding: dict[str, Any] = {
            "invariant": kind,
            "operation_id": op.id,
            "operation_type": op.type,
            "dataset": dataset.name,
            "source_file": dataset.source_file,
            "sheet": dataset.sheet,
            "source_records": len(dataset.records),
            "checked": 0,
            "violations": [],
            "samples": [],
            "passed": True,
        }

        if kind in ("source_value_preservation", "no_fabricated_values"):
            scales = dataset.scales
            # Geometry read from the data is a source value too. A drawing of
            # seven holes has no text at all, so without this the invariant
            # would have nothing to say about it.
            for primitive in primitives:
                origin = primitive.derivation or {}
                source_row = origin.get("source_row")
                reads = origin.get("source_values")
                if not isinstance(reads, dict) or source_row is None:
                    continue
                for field, used in reads.items():
                    source_field = identity_source_field(dataset, field)
                    raw, traced = _raw_cell(dataset, source_row, source_field)
                    finding["checked"] += 1
                    if not traced:
                        finding["violations"].append({
                            "primitive_id": primitive.id, "source_row": source_row,
                            "field": field, "expected_source_value": None,
                            "drawn": used,
                            "reason": "no source cell corresponds to this value",
                        })
                        continue
                    if kind == "no_fabricated_values":
                        continue
                    scale = scales.get(source_field, 1.0)
                    raw_number = _as_float(raw)
                    ok = (raw_number is not None
                          and abs(raw_number * scale - float(used)) <= 1e-9)
                    record = {
                        "primitive_id": primitive.id, "source_row": source_row,
                        "field": field, "expected_source_value": raw, "drawn": used,
                        "method": ("exact numeric comparison" if scale == 1.0
                                   else f"source value x{scale:g}"),
                    }
                    record["reason"] = record["method"]
                    if ok:
                        if len(finding["samples"]) < 8:
                            finding["samples"].append(record)
                    else:
                        finding["violations"].append(record)

            for primitive in primitives:
                origin = primitive.derivation or {}
                field = displayed_field(origin)
                source_row = origin.get("source_row")
                if primitive.kind != "add_text" or not field or source_row is None:
                    # Rules and borders carry no value at all, and a heading or
                    # title is a label the plan supplies rather than a cell read
                    # from the source. Only values with a source record behind
                    # them are source values.
                    continue
                drawn = str(primitive.params.get("text", ""))
                raw, traced = _raw_cell(dataset, source_row, field)
                finding["checked"] += 1
                if not traced:
                    finding["violations"].append({
                        "primitive_id": primitive.id, "source_row": source_row,
                        "field": field, "expected_source_value": None, "drawn": drawn,
                        "reason": "no source cell corresponds to this drawn value",
                    })
                    continue
                if kind == "no_fabricated_values":
                    continue
                ok, method = _preservation_verdict(raw, drawn, scales.get(field, 1.0))
                record = {
                    "primitive_id": primitive.id, "source_row": source_row, "field": field,
                    "expected_source_value": raw, "drawn": drawn, "method": method,
                    "reason": method,
                }
                if ok:
                    if len(finding["samples"]) < 5:
                        finding["samples"].append(record)
                else:
                    finding["violations"].append(record)
            if kind == "no_fabricated_values" and plan.assumptions:
                finding["assumptions"] = list(plan.assumptions)[:10]
                finding["passed"] = False
                evidence.append(
                    f"{op.id} ({op.type}): every drawn value traces to a source cell, but the "
                    f"plan declares {len(plan.assumptions)} assumption(s) that only a reviewer "
                    "can accept: " + "; ".join(str(a)[:120] for a in plan.assumptions[:3])
                )

        elif kind == "source_order_preserved":
            # Checked for any data-driven operation, visible or not. Visibility
            # decides whether an *unrequested* reordering is worth reporting as
            # a contradiction; when the request explicitly asks for source
            # order, expansion order is deterministic and provable, so prove it.
            drawn = drawn_order(primitives)
            # Source order is the file's own row order, so ascending source_row.
            # Comparing against the dataset's record order would compare a
            # reordered dataset with itself and always agree.
            source_order = sorted(drawn)
            finding["checked"] = len(drawn)
            finding["drawn_order"] = drawn[:40]
            finding["source_order"] = source_order[:40]
            if drawn != source_order:
                finding["violations"].append({
                    "source_row": None, "field": None,
                    "expected_source_value": source_order[:12],
                    "drawn": drawn[:12],
                    "reason": "records were drawn in a different order from the source file",
                })

        elif kind == "record_coverage":
            drawn_rows = {int((p.derivation or {}).get("source_row"))
                          for p in primitives
                          if (p.derivation or {}).get("source_row") is not None}
            source_rows = {int(r["source_row"]) for r in dataset.records}
            finding["checked"] = len(source_rows)
            finding["records_drawn"] = len(drawn_rows & source_rows)
            for row in sorted(source_rows - drawn_rows)[:20]:
                finding["violations"].append({
                    "source_row": row, "field": None, "expected_source_value": None,
                    "drawn": None, "reason": "source record produced no entity",
                })
            for row in sorted(dataset.excluded_source_rows)[:20]:
                finding["violations"].append({
                    "source_row": row, "field": None, "expected_source_value": None,
                    "drawn": None, "reason": "source row excluded before the drawing was built",
                })
            for skip in dataset.skipped[:20]:
                finding["violations"].append({
                    "source_row": skip.source_row, "field": skip.field,
                    "expected_source_value": skip.raw_value, "drawn": None,
                    "reason": f"source row not read: {skip.reason}",
                })

        elif kind == "no_duplicate_records":
            seen: dict[tuple, str] = {}
            for primitive in primitives:
                origin = primitive.derivation or {}
                source_row = origin.get("source_row")
                if source_row is None:
                    continue
                key = (int(source_row), origin.get("field"), origin.get("part"),
                       origin.get("column_index"))
                finding["checked"] += 1
                if key in seen:
                    finding["violations"].append({
                        "primitive_id": primitive.id, "source_row": source_row,
                        "field": origin.get("field"), "drawn": primitive.params.get("text"),
                        "expected_source_value": None,
                        "reason": f"already drawn by {seen[key]}",
                    })
                else:
                    seen[key] = primitive.id

        elif kind == "text_fits_cell":
            overflows = table_overflow.get(op.id, [])
            finding["checked"] = sum(
                1 for p in primitives if p.kind == "add_text" and (p.derivation or {}).get("field")
            )
            for item in overflows[:20]:
                finding["violations"].append({
                    "source_row": item.get("source_row"), "field": item.get("field"),
                    "expected_source_value": item.get("text"), "drawn": item.get("text"),
                    "reason": (
                        f"needs {item.get('required_width')} of "
                        f"{item.get('available_width')} available width in column "
                        f"{item.get('column')!r}"
                    ),
                })

        finding["passed"] = finding["passed"] and not finding["violations"]
        if finding["violations"]:
            shown = finding["violations"][:5]
            evidence.append(
                f"{op.id} ({op.type}), dataset {dataset.name!r} from "
                f"{dataset.sheet!r} of {dataset.source_file}: "
                f"{len(finding['violations'])} of {finding['checked']} checked value(s) "
                f"fail {kind}: " + "; ".join(
                    f"source row {v.get('source_row')} field {v.get('field')!r} "
                    f"expected {v.get('expected_source_value')!r} drawn {v.get('drawn')!r}"
                    f" ({v.get('reason', '')})".rstrip(" ()")
                    for v in shown
                )
            )
        findings.append(finding)

    checked = sum(int(f.get("checked") or 0) for f in findings)
    if any(not f.get("passed") for f in findings):
        status = "missing"
    elif checked == 0:
        # Providers exist but produced nothing to check. That is not proof.
        status = "unverifiable"
        evidence.append(
            f"The plan's {', '.join(op.type for op in operations)} operation(s) produced no "
            f"data-derived values, so {kind} could not be established either way."
        )
    else:
        status = "satisfied"
        evidence.extend(
            f"{f['operation_id']} ({f['operation_type']}), dataset {f['dataset']!r} from "
            f"{f['sheet']!r} of {f['source_file']}: {f['checked']} value(s) checked against "
            f"their source cells, {len(f['violations'])} violation(s)."
            for f in findings
        )

    return {
        "invariant": kind,
        "status": status,
        "operation_ids": [op.id for op in operations],
        "checked": checked,
        "evidence": evidence,
        "findings": findings,
    }
