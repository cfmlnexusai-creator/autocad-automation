"""Deterministic requirement verification.

Checks the AI's own claims rather than trusting them. Each operation declares
which requirements it satisfies; this module counts what those operations
actually produce once expanded, and compares it against the requirement's
coverage rule.

A requirement with a coverage rule gets an arithmetic verdict. A requirement
asserting a property of the drawing process rather than countable content --
"preserve all source values exactly" -- is settled by ``invariants``, which
proves it against the source file directly and does not consult ``satisfies``
at all. A requirement that fits none of these is reported ``unverifiable`` here
and left for the AI-assisted semantic pass -- it is never quietly counted as
satisfied.

Nothing in this module knows what a column, a hole or a grid line is.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from domain.geometry import cluster_values
from domain.tables import resolved_column_widths, resolved_row_height
from domain.validators.invariants import (
    INVARIANTS,
    classify_invariants,
    drawn_order,
    order_is_visible,
    verify_invariant,
)
from domain.models.operations import PRIMITIVE_KINDS_BY_OPERATION
from domain.models.program import ENTITIES_PER_PRIMITIVE
from domain.validators.hatch_voids import check_hatch_voids
from domain.validators.stated_values import check_stated_values
from domain.models import (
    DrawingPlan,
    ExecutionProgram,
    NormalizedDataset,
    Requirement,
    RequirementCoverage,
    RequirementReport,
)

#: Operations that only prepare the drawing and produce no entities.
_NON_DRAWING = {"create_layer"}


def _expected_count(
    requirement: Requirement, datasets: dict[str, NormalizedDataset]
) -> tuple[int | None, str | None]:
    """How many entities the requirement's coverage rule demands."""
    spec = requirement.coverage
    if spec is None:
        return None, None

    dataset = datasets.get(spec.dataset)
    if dataset is None:
        return None, f"dataset {spec.dataset!r} is not available"

    if spec.mode == "at_least_one":
        return 1, None
    if spec.mode == "every_record":
        return len(dataset.records), None
    if spec.mode == "distinct_values":
        if not spec.field:
            return None, "distinct_values coverage needs a field"
        values = [r.get(spec.field) for r in dataset.records]
        numeric = [float(v) for v in values if isinstance(v, (int, float))]
        if numeric and len(numeric) == len(values):
            return len(cluster_values(numeric, spec.tolerance)), None
        return len({str(v) for v in values if v is not None}), None
    return None, f"unknown coverage mode {spec.mode!r}"


def resolve_invariants(requirement: Requirement) -> list[str]:
    """Every capability invariant a requirement asserts.

    A typed rule always wins: a requirement that states table content or a
    countable rule is checked by that rule, not by an invariant. Otherwise the
    planner's own declaration is taken together with whatever the text itself
    asserts -- so a requirement the planner forgot to wire up, or wired up only
    partly, is still verified in full rather than reported unsatisfiable.
    """
    if requirement.table is not None or requirement.coverage is not None:
        return []
    found = classify_invariants(requirement.text)
    if requirement.invariant and requirement.invariant not in found:
        found.insert(0, requirement.invariant)
    return found


def resolve_invariant(requirement: Requirement) -> str | None:
    """The first invariant a requirement asserts, or None."""
    found = resolve_invariants(requirement)
    return found[0] if found else None


def verify_table_integrity(plan, program, datasets: dict, standards: dict | None = None) -> list[dict]:
    """Compare source-derived placements and rules against expanded primitives."""
    from domain.tables import layout_for_table

    by_operation = defaultdict(list)
    for primitive in program.primitives:
        by_operation[primitive.plan_operation_id].append(primitive)

    findings = []
    for op in plan.operations:
        if op.type != "draw_table_from_data":
            continue
        dataset = datasets.get(op.dataset)
        if dataset is None:
            findings.append({"operation_id": op.id, "passed": False,
                             "problems": [f"dataset {op.dataset!r} is not available"]})
            continue

        records = dataset.records[:op.max_rows]
        layout = layout_for_table(op, records, standards)
        problems = []
        mismatches = []
        if len(records) != len(dataset.records):
            problems.append(f"{len(dataset.records) - len(records)} source records omitted")
        if layout.overflows:
            for item in layout.overflows[:12]:
                row = (f"source row {item['source_row']}" if item["part"] == "cell" else "header")
                problems.append(
                    f"{row}, column {item['column_index'] + 1} {item['column']!r} "
                    f"(field {item['field']!r}), text {item['text']!r}: estimated "
                    f"{item['required_width']:.2f} width at minimum scale "
                    f"{item['minimum_width_factor']:.2f}, available {item['available_width']:.2f}; "
                    f"text height {item['text_height']:g}, available {item['available_height']:g}. "
                    "Ask which presentation constraint may change."
                )

        drawn = {}
        invalid_rows = set()
        rules = Counter()
        for primitive in by_operation[op.id]:
            d = primitive.derivation or {}
            part = d.get("part")
            if primitive.kind == "draw_line" and part in ("horizontal_rule", "vertical_rule"):
                rules[(tuple(primitive.params["start"]), tuple(primitive.params["end"]))] += 1
                continue
            if primitive.kind != "add_text" or d.get("dataset") != op.dataset:
                problems.append(f"unexpected primitive {primitive.id}")
                continue
            key = (part, d.get("row_index"), d.get("column_index"))
            if key in drawn:
                problems.append(f"duplicate text placement {key}")
                if part == "cell":
                    invalid_rows.add(d.get("row_index"))
            drawn[key] = primitive

        expected_rules = Counter(
            [((x1, y), (x2, y)) for x1, x2, y in layout.horizontal_lines]
            + [((x, y1), (x, y2)) for x, y1, y2 in layout.vertical_lines]
        )
        if rules != expected_rules:
            problems.append("table borders or separators differ from the layout")

        cells_drawn = sum(key[0] == "cell" for key in drawn)
        headings_drawn = sum(key[0] == "heading" for key in drawn)
        for placement in layout.texts:
            key = (placement.kind, placement.row_index, placement.column_index)
            actual = drawn.pop(key, None)
            if actual is None and not placement.text:
                continue
            title = placement.kind in ("title", "subtitle")
            height = (op.title_height or op.text_height * 1.6) if title else op.text_height
            expected = {"text": placement.text, "position": [placement.x, placement.y],
                        "height": height, "justify": placement.align, "rotation": 0.0,
                        "width_factor": placement.width_factor}
            if (actual is None or actual.params != expected
                    or actual.source_row != placement.source_row
                    or (actual.derivation or {}).get("field") != placement.field):
                if placement.kind == "cell":
                    invalid_rows.add(placement.row_index)
                mismatches.append({
                    "part": placement.kind, "row_index": placement.row_index,
                    "source_row": placement.source_row, "field": placement.field,
                    "expected": placement.text,
                    "drawn": actual.params.get("text") if actual else None,
                    "expected_position": expected["position"],
                    "drawn_position": actual.params.get("position") if actual else None,
                })
        if mismatches:
            problems.append(f"{len(mismatches)} text placement(s) differ from the source layout")
        if drawn:
            problems.append(f"{len(drawn)} unexpected text placement(s)")
        fields = [column.field for column in op.columns]
        findings.append({
            "operation_id": op.id, "dataset": op.dataset, "passed": not problems,
            "source_records": len(dataset.records),
            "records_drawn": sum(index not in invalid_rows for index in range(len(records))),
            "fields_not_displayed": [name for name in dataset.field_names
                                     if name not in fields and name != "source_row"],
            "columns": len(fields), "cells_expected": len(dataset.records) * len(fields),
            "cells_drawn": cells_drawn, "headings_drawn": headings_drawn,
            "empty_cells": sum(p.kind == "cell" and not p.text for p in layout.texts),
            "problems": problems, "mismatches": mismatches[:20],
            "overflow": layout.overflows[:20],
        })
    return findings


def coincident_geometry(program) -> list[str]:
    """Identical geometry of one kind on one layer, named by both operations.

    Compared on the parameters that place and size an entity, so two labels
    with different text at one point are not reported, and the same label
    drawn twice is.
    """
    seen: dict[tuple, str] = {}
    problems: list[str] = []
    for primitive in program.primitives:
        if primitive.kind in _NON_DRAWING:
            continue
        params = primitive.params or {}
        shape = tuple(
            sorted(
                (key, repr(value)) for key, value in params.items()
                if key not in ("text_height", "leader_length")
            )
        )
        key = (primitive.kind, primitive.layer, shape)
        first = seen.get(key)
        if first is None:
            seen[key] = primitive.plan_operation_id
        elif len(problems) < 20:
            where = (f"{first} and {primitive.plan_operation_id}"
                     if first != primitive.plan_operation_id
                     else f"{first} twice")
            problems.append(
                f"{where} draw the same {primitive.kind} at the same place on "
                f"layer {primitive.layer!r}. Remove the duplicate; two entities "
                "on top of each other print as one and are counted as two."
            )
    return problems


def verify_requirements(
    plan: DrawingPlan,
    program: ExecutionProgram,
    datasets: dict[str, NormalizedDataset] | None = None,
    standards: dict | None = None,
) -> RequirementReport:
    datasets = datasets or {}

    # Entities actually produced, grouped by the plan operation that made them
    # and by primitive kind, so a coverage rule can count only what it means.
    entities_by_operation: dict[str, int] = defaultdict(int)
    kinds_by_operation: dict[str, Counter] = defaultdict(Counter)
    for primitive in program.primitives:
        if primitive.kind in _NON_DRAWING:
            continue
        entities_by_operation[primitive.plan_operation_id] += 1
        kinds_by_operation[primitive.plan_operation_id][primitive.kind] += 1

    def count_for(operation_ids: list[str], kinds: list[str] | None) -> int:
        if not kinds:
            return sum(entities_by_operation.get(op_id, 0) for op_id in operation_ids)
        wanted = set(kinds)
        return sum(
            n
            for op_id in operation_ids
            for kind, n in kinds_by_operation.get(op_id, {}).items()
            if kind in wanted
        )

    operations_by_id = {op.id: op for op in plan.operations}
    claims: dict[str, list[str]] = defaultdict(list)
    for op in plan.operations:
        for requirement_id in op.satisfies:
            claims[requirement_id].append(op.id)

    known_ids = {r.id for r in plan.requirements}
    coverage: list[RequirementCoverage] = []
    contradictions: list[str] = []

    for requirement_id, operation_ids in claims.items():
        if requirement_id not in known_ids:
            contradictions.append(
                f"operations {operation_ids} claim unknown requirement {requirement_id!r}"
            )

    tables = verify_table_integrity(plan, program, datasets, standards)
    checked_tables = {finding["operation_id"]: finding for finding in tables}

    def records_for(op):
        dataset = datasets.get(op.dataset)
        return dataset.records[:op.max_rows] if dataset else []

    # Invariants are verified once per kind and shared by every requirement
    # that asserts them: the evidence is a property of the plan, not of which
    # requirement happens to mention it.
    invariant_verdicts: dict[str, dict] = {}

    def invariant_verdict(kind: str) -> dict:
        if kind not in invariant_verdicts:
            invariant_verdicts[kind] = verify_invariant(
                kind, plan, program, datasets, tables
            )
        return invariant_verdicts[kind]

    for requirement in plan.requirements:
        operation_ids = claims.get(requirement.id, [])
        kinds = resolve_invariants(requirement)
        if kinds:
            verdicts = [invariant_verdict(kind) for kind in kinds]
            statuses = {verdict["status"] for verdict in verdicts}
            # Every asserted invariant has to hold. A failure anywhere fails the
            # requirement; anything the engine cannot settle leaves it open.
            if "missing" in statuses:
                status = "missing"
            elif "unverifiable" in statuses:
                status = "unverifiable"
            else:
                status = "satisfied"
            evidence = [
                f"[{verdict['invariant']}] {line}"
                for verdict in verdicts for line in verdict["evidence"]
            ]
            note = (
                "; ".join(INVARIANTS[kind]["description"] for kind in kinds)
                if status == "satisfied"
                else "; ".join(
                    line for verdict in verdicts if verdict["status"] != "satisfied"
                    for line in verdict["evidence"]
                )
            )
            coverage.append(RequirementCoverage(
                requirement_id=requirement.id, text=requirement.text,
                kind=requirement.kind, mandatory=requirement.mandatory,
                status=status, method="capability_invariant",
                operation_ids=sorted(
                    {op_id for verdict in verdicts for op_id in verdict["operation_ids"]}
                ) or operation_ids,
                actual=sum(int(verdict.get("checked") or 0) for verdict in verdicts),
                evidence=evidence[:12],
                invariant=", ".join(kinds),
                note=note[:300],
            ))
            continue
        if requirement.table:
            spec = requirement.table
            drawing_ids = [
                op_id for op_id in operation_ids if operations_by_id[op_id].type not in _NON_DRAWING
            ]
            table_ids = [op_id for op_id in drawing_ids if op_id in checked_tables]
            evidence = []
            if len(table_ids) != 1 or len(drawing_ids) != 1:
                types = sorted({operations_by_id[op_id].type for op_id in drawing_ids})
                hint = ""
                if drawing_ids and not table_ids:
                    hint = (
                        f" {requirement.id} carries a table rule but is served by "
                        f"{types}, which draw no table. A table rule describes a "
                        "draw_table_from_data operation only: for other geometry use a "
                        "coverage rule, or state the requirement so Python can verify it "
                        "as a capability invariant."
                    )
                evidence.append(
                    f"Expected one claiming drawing operation of type draw_table_from_data, "
                    f"found {drawing_ids!r} after excluding setup operations.{hint}"
                )
            for op_id in table_ids:
                op = operations_by_id[op_id]
                finding = checked_tables[op_id]
                checks = {
                    "dataset": (spec.dataset, op.dataset),
                    "fields": (spec.fields, [column.field for column in op.columns]),
                    "headings": (spec.headings, [column.heading for column in op.columns]),
                    "title": (spec.title, op.title),
                    "subtitle": (spec.subtitle, op.subtitle),
                    "origin": (spec.origin, tuple(op.origin[:2])),
                    "origin_anchor": (spec.origin_anchor, op.origin_anchor),
                    # Resolved widths, because a width Python computed to fit
                    # the content is still the width the drawing has.
                    "column_widths": (spec.column_widths,
                                      resolved_column_widths(op, records_for(op))),
                    "row_height": (spec.row_height, resolved_row_height(op, standards)),
                    "text_height": (spec.text_height, op.text_height),
                    "source_records": (spec.source_record_count, finding.get("source_records")),
                    "full_grid": (True if spec.full_grid else None, op.show_outer_border
                                  and op.show_row_separators and op.show_column_separators),
                }
                evidence.extend(
                    f"{op_id} (draw_table_from_data), dataset {op.dataset!r}, {rule}: "
                    f"expected {want!r}, found {actual!r}"
                    for rule, (want, actual) in checks.items()
                    if want is not None and want != actual
                )
                if not spec.allow_subset and op.dataset in datasets:
                    excluded = datasets[op.dataset].excluded_source_rows
                    if excluded:
                        evidence.append(f"{op_id}: dataset {op.dataset!r} excluded source rows {excluded[:10]}")
                evidence.extend(f"{op_id}: {problem}" for problem in finding["problems"])
            coverage.append(RequirementCoverage(
                requirement_id=requirement.id, text=requirement.text,
                kind=requirement.kind, mandatory=requirement.mandatory,
                status="missing" if evidence else "satisfied",
                method="deterministic", operation_ids=operation_ids,
                evidence=evidence, note="; ".join(evidence) if evidence else None,
            ))
            continue
        if any(op_id in checked_tables for op_id in operation_ids):
            coverage.append(RequirementCoverage(
                requirement_id=requirement.id, text=requirement.text, kind=requirement.kind,
                mandatory=requirement.mandatory, status="missing", method="deterministic",
                operation_ids=operation_ids,
                note="Table operations require a typed table rule; primitive counts cannot verify a table.",
            ))
            continue
        kinds = requirement.coverage.entity_kinds if requirement.coverage else None
        invalid_kinds = sorted(set(kinds or ()) - ENTITIES_PER_PRIMITIVE.keys())
        actual = count_for(operation_ids, kinds)
        if invalid_kinds:
            contradictions.append(
                f"{requirement.id}: coverage.entity_kinds contains unsupported primitive kinds "
                f"{invalid_kinds}. Use the expanded primitive kinds "
                f"{sorted(ENTITIES_PER_PRIMITIVE)}, or a table rule for table operations."
            )
        if kinds and operation_ids:
            producible = {
                kind
                for op_id in operation_ids if op_id in operations_by_id
                for kind in PRIMITIVE_KINDS_BY_OPERATION.get(
                    operations_by_id[op_id].type, ())
            }
            if producible and not (set(kinds) & producible):
                contradictions.append(
                    f"{requirement.id}: coverage.entity_kinds {sorted(set(kinds))} names no "
                    f"primitive produced by its claiming operations "
                    f"{operation_ids}, which produce {sorted(producible)}. The count is "
                    "zero because of the filter, not because the geometry is missing."
                )
        expected, problem = _expected_count(requirement, datasets)
        pile_detail = (
            operations_by_id.get(operation_ids[0]) if len(operation_ids) == 1 else None
        )
        closed_inventory = pile_detail is not None and pile_detail.type == "draw_pile_cap_detail"
        if closed_inventory:
            from domain.pile_cap_detail import PileCapDetailInput, expected_entity_count

            spec = requirement.coverage
            if (spec is None or spec.dataset != pile_detail.dataset
                    or spec.mode != "at_least_one" or kinds):
                contradictions.append(f"{requirement.id}: expect complete pile-cap source coverage.")
            else:
                data = datasets[pile_detail.dataset]
                source = PileCapDetailInput.model_validate_json(data.records[0]["specification"])
                expected = expected_entity_count(source)
        evidence = [
            f"{op_id} ({operations_by_id[op_id].type}) -> {entities_by_operation.get(op_id, 0)} entities"
            for op_id in operation_ids
            if op_id in operations_by_id
        ]

        if not operation_ids:
            coverage.append(
                RequirementCoverage(
                    requirement_id=requirement.id,
                    text=requirement.text,
                    kind=requirement.kind,
                    mandatory=requirement.mandatory,
                    status="missing",
                    method="deterministic",
                    expected=expected,
                    actual=0,
                    note="no operation claims this requirement",
                )
            )
            continue

        if expected is None:
            # No countable rule: this needs judgement, not arithmetic.
            coverage.append(
                RequirementCoverage(
                    requirement_id=requirement.id,
                    text=requirement.text,
                    kind=requirement.kind,
                    mandatory=requirement.mandatory,
                    status="unverifiable",
                    method="deterministic",
                    operation_ids=operation_ids,
                    actual=actual,
                    evidence=evidence,
                    note=problem or "no coverage rule; needs semantic review",
                )
            )
            continue

        if closed_inventory and actual > expected:
            status = "partial"
            note = f"{actual - expected} unexpected pile-cap entities"
        elif actual >= expected:
            status = "satisfied"
            note = None
            # Over-counting means several operation types were lumped together,
            # so a shortfall in one of them could be hidden by a surplus in
            # another. Say so rather than letting the tick mark stand alone.
            if not kinds and expected and actual > expected * 1.5:
                note = (
                    f"{actual} entities counted against an expected {expected}: several "
                    "operation types claim this requirement, so this count cannot prove "
                    "each of them is complete. Set coverage.entity_kinds to discriminate."
                )
        elif actual > 0:
            status = "partial"
            note = f"{expected - actual} of {expected} expected entities are missing"
        else:
            status = "missing"
            note = "the claiming operations produced no entities"

        coverage.append(
            RequirementCoverage(
                requirement_id=requirement.id,
                text=requirement.text,
                kind=requirement.kind,
                mandatory=requirement.mandatory,
                status=status,  # type: ignore[arg-type]
                method="deterministic",
                operation_ids=operation_ids,
                expected=expected,
                actual=actual,
                evidence=evidence,
                note=note,
            )
        )

    # A reordered schedule is a different document. The planner may sort when
    # the request asks for it, but an unasked-for sort silently rewrites the
    # client's data, so it has to be stated rather than slipped in.
    wording = " ".join(
        [plan.user_prompt or ""]
        + [requirement.text for requirement in plan.requirements]
        + [str(assumption) for assumption in plan.assumptions]
    ).lower()
    reordering_requested = any(
        word in wording for word in
        ("sort", "order", "ascending", "descending", "group", "alphabetic", "sequence")
    )
    primitives_by_operation: dict[str, list] = defaultdict(list)
    for primitive in program.primitives:
        primitives_by_operation[primitive.plan_operation_id].append(primitive)
    for op in plan.operations:
        dataset = datasets.get(getattr(op, "dataset", None))
        if dataset is None or not order_is_visible(op, dataset):
            continue
        drawn = drawn_order([
            p for p in primitives_by_operation.get(op.id, [])
            if (p.derivation or {}).get("dataset") == dataset.name
        ])
        if not drawn:
            continue
        # Ascending source_row is the order the file lists the records in. The
        # dataset's own order cannot be the reference: a transformation may
        # already have rewritten it.
        expected = sorted(drawn)
        if drawn != expected and not reordering_requested:
            contradictions.append(
                f"{op.id} draws dataset {dataset.name!r} in the order {drawn[:8]} but the "
                f"source file lists those records as {expected[:8]}. Nothing in the request "
                f"asks for a different order"
                + (f"; the dataset was built with transformations "
                   f"{[t.get('type') for t in dataset.transformations]}"
                   if dataset.transformations else "")
                + ". Draw the records in source order, or state the ordering the user asked for."
            )

    # Source-data coverage: a skipped row is data the user supplied and did not get.
    for name in plan.datasets:
        dataset = datasets.get(name)
        if dataset and dataset.skipped_rows:
            contradictions.append(
                f"dataset {name!r} skipped {len(dataset.skipped_rows)} source row(s) "
                f"{dataset.skipped_rows[:10]}; that data is not in the drawing"
            )

    unmapped = [
        op.id
        for op in plan.operations
        if not op.satisfies and op.type not in _NON_DRAWING
    ]

    for finding in tables:
        if not finding.get("passed"):
            for problem in finding.get("problems", []):
                contradictions.append(f"table {finding['operation_id']}: {problem}")

    mandatory_gaps = [
        c for c in coverage if c.mandatory and c.status != "satisfied"
    ]
    contradictions.extend(coincident_geometry(program))

    stated = check_stated_values(plan, program)
    voids = check_hatch_voids(plan, program)
    passed = not mandatory_gaps and not contradictions and not stated and not voids
    return RequirementReport(
        stated_values=stated,
        hatch_voids=voids,
        job_id=plan.job_id,
        plan_hash=plan.plan_hash(),
        passed=passed,
        deterministic_only=True,
        coverage=coverage,
        unmapped_operations=unmapped,
        contradictions=contradictions,
        table_integrity=tables,
        invariants=list(invariant_verdicts.values()),
    )


def merge_semantic_review(
    report: RequirementReport, verdicts: dict[str, dict]
) -> RequirementReport:
    """Fold an AI-assisted pass into a deterministic report.

    Semantic verdicts may only resolve requirements the deterministic pass left
    ``unverifiable``. They can never overturn an arithmetic result: a count that
    came up short stays short regardless of what the model says about it.
    """
    for item in report.coverage:
        if item.status != "unverifiable":
            continue
        verdict = verdicts.get(item.requirement_id)
        if not verdict:
            continue
        status = verdict.get("status")
        if status not in ("satisfied", "partial", "missing"):
            continue
        item.status = status  # type: ignore[assignment]
        item.method = "ai_assisted"
        item.note = (verdict.get("reason") or item.note or "")[:300]

    report.deterministic_only = False
    mandatory_gaps = [
        c for c in report.coverage if c.mandatory and c.status in ("partial", "missing")
    ]
    still_unverified = [c for c in report.coverage if c.mandatory and c.status == "unverifiable"]
    # A semantic verdict is judgement about prose. An unrealised stated value is
    # arithmetic over the drawn geometry, so the AI pass cannot wave it away --
    # for the same reason a count that came up short stays short.
    report.passed = (not mandatory_gaps and not report.contradictions
                     and not still_unverified and not report.stated_values
                     and not report.hatch_voids)
    return report
