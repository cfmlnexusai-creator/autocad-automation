"""Deterministic requirement verification.

Checks the AI's own claims rather than trusting them. Each operation declares
which requirements it satisfies; this module counts what those operations
actually produce once expanded, and compares it against the requirement's
coverage rule.

A requirement with a coverage rule gets an arithmetic verdict. A requirement
without one is reported ``unverifiable`` here and left for the AI-assisted
semantic pass -- it is never quietly counted as satisfied.

Nothing in this module knows what a column, a hole or a grid line is.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from domain.geometry import cluster_values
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


def verify_requirements(
    plan: DrawingPlan,
    program: ExecutionProgram,
    datasets: dict[str, NormalizedDataset] | None = None,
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

    for requirement in plan.requirements:
        operation_ids = claims.get(requirement.id, [])
        kinds = requirement.coverage.entity_kinds if requirement.coverage else None
        actual = count_for(operation_ids, kinds)
        expected, problem = _expected_count(requirement, datasets)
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

        if actual >= expected:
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

    mandatory_gaps = [
        c for c in coverage if c.mandatory and c.status in ("partial", "missing")
    ]
    passed = not mandatory_gaps and not contradictions

    return RequirementReport(
        job_id=plan.job_id,
        plan_hash=plan.plan_hash(),
        passed=passed,
        deterministic_only=True,
        coverage=coverage,
        unmapped_operations=unmapped,
        contradictions=contradictions,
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
    report.passed = not mandatory_gaps and not report.contradictions and not still_unverified
    return report
