"""Execution: validate, expand, verify requirements, approve, draw, verify, report.

Shared by the CLI and the MCP server, so there is no path to AutoCAD that skips
validation or approval.

Three different questions are answered and reported separately, because they
can disagree:

* **plan validity** -- is the plan internally coherent and within standards?
* **requirement completeness** -- does the plan do what the user asked for?
* **CAD verification** -- did AutoCAD create what the plan said?

A job is only called a success when all three hold.
"""

from __future__ import annotations

import time
from pathlib import Path

from application.services.dataset_service import DatasetStore
from application.services.plan_service import PlanService
from config.settings import VERSIONS, Settings
from domain.exceptions import (
    ApprovalRejectedError,
    CadAutomationError,
    DrawingValidationError,
    UncertainCompletionError,
)
from domain.models import (
    ApprovalSource,
    DrawingPlan,
    ExecutionProgram,
    ExecutionReport,
    NormalizedDataset,
    RequirementReport,
    ValidationReport,
    utc_now,
)
from domain.operations import expand_plan
from domain.validators import verify_requirements
from domain.validators.requirements import merge_semantic_review
from infrastructure.autocad.adapter import AutoCadAdapter, DryRunAdapter
from infrastructure.logging.setup import get_logger

log = get_logger("execution_service")

REPORT_FILENAME = "execution_report.json"
PROGRAM_FILENAME = "execution_program.json"
REQUIREMENTS_FILENAME = "requirement_report.json"


class ExecutionService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.plans = PlanService(settings)
        self.datasets = DatasetStore(settings.outputs_dir)

    # -- steps that can be run on their own -------------------------------- #

    def validate(self, plan: DrawingPlan) -> ValidationReport:
        return self.plans.validate(plan)

    def expand(
        self, plan: DrawingPlan, datasets: dict[str, NormalizedDataset] | None = None
    ) -> ExecutionProgram:
        if datasets is None:
            datasets = self.datasets.load_all(plan.job_id, plan.datasets or None)
        program = expand_plan(plan, datasets, self.settings.standards())
        path = self.settings.job_dir(plan.job_id) / PROGRAM_FILENAME
        path.write_text(program.model_dump_json(indent=2), encoding="utf-8")
        log.info(
            "expanded %d operations into %d primitives (%d entities)",
            len(plan.operations), len(program.primitives), program.expected_entities,
        )
        return program

    def check_requirements(
        self, plan: DrawingPlan, program: ExecutionProgram | None = None,
        datasets: dict[str, NormalizedDataset] | None = None,
        *, persist: bool = True,
    ) -> RequirementReport:
        """Deterministic requirement completeness, saved to the job directory."""
        if datasets is None:
            datasets = self.datasets.load_all(plan.job_id, plan.datasets or None)
        program = program or expand_plan(plan, datasets, self.settings.standards())
        report = verify_requirements(plan, program, datasets, self.settings.standards())
        path = self.settings.job_dir(plan.job_id) / REQUIREMENTS_FILENAME
        if persist and report.unverifiable and path.is_file():
            try:
                previous = RequirementReport.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = None
            if (previous is not None and not previous.deterministic_only
                    and previous.job_id == plan.job_id and previous.plan_hash == plan.plan_hash()
                    and previous.semantic_context == self.plans.context_hashes(plan, datasets, program)):
                report = merge_semantic_review(report, {
                    item.requirement_id: {"status": item.status, "reason": item.note}
                    for item in previous.coverage if item.method == "ai_assisted"
                })
                report.semantic_context = previous.semantic_context
        if persist:
            path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        counts = report.counts()
        log.info(
            "requirements %s: %d satisfied, %d partial, %d missing, %d unverifiable",
            "complete" if report.passed else "INCOMPLETE",
            counts["satisfied"], counts["partial"], counts["missing"], counts["unverifiable"],
        )
        return report

    def save_requirement_report(
        self, plan: DrawingPlan, report: RequirementReport
    ) -> Path:
        path = self.settings.job_dir(plan.job_id) / REQUIREMENTS_FILENAME
        if not report.deterministic_only and report.semantic_context is None:
            report.semantic_context = self.plans.context_hashes(plan)
        path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        return path

    # -- the whole thing ---------------------------------------------------- #

    def execute(
        self,
        plan: DrawingPlan,
        *,
        dry_run: bool = False,
        grant_approval: ApprovalSource | None = None,
        approval_context: dict[str, str | None] | None = None,
        timings: dict[str, int] | None = None,
    ) -> ExecutionReport:
        """Execute an approved plan.

        ``grant_approval`` is the only way an approval record gets written, and
        only the CLI's human-facing paths pass it. Every caller -- including
        MCP -- then has to satisfy ``check_approval`` against the exact plan.
        A report is always written, including on failure.
        """
        job_dir = self.settings.job_dir(plan.job_id)
        timings = timings if timings is not None else {}
        started = utc_now()
        t0 = time.perf_counter()

        self.plans.save(plan)
        datasets = self.datasets.load_all(plan.job_id, plan.datasets or None)

        t_validate = time.perf_counter()
        validation = self.plans.validate(plan, datasets)
        timings["plan_validation"] = int((time.perf_counter() - t_validate) * 1000)

        if not validation.passed:
            raise DrawingValidationError(
                f"{len(validation.errors)} validation error(s); nothing was drawn.",
                details={
                    "job_id": plan.job_id,
                    "problems": [f"[{i.code}] {i.message}" for i in validation.errors[:20]],
                },
            )
        if plan.requires_clarification:
            raise DrawingValidationError(
                "The plan is incomplete and asks for clarification; nothing was drawn.",
                details={"job_id": plan.job_id, "questions": plan.clarification_questions},
            )

        t_expand = time.perf_counter()
        program = self.expand(plan, datasets)
        timings["plan_expansion"] = int((time.perf_counter() - t_expand) * 1000)

        t_req = time.perf_counter()
        requirements = self.check_requirements(plan, program, datasets)
        timings["requirement_verification"] = int((time.perf_counter() - t_req) * 1000)
        if not requirements.passed:
            raise DrawingValidationError(
                "Mandatory drawing requirements remain unresolved; nothing was drawn.",
                details={"job_id": plan.job_id, "problems": requirements.as_feedback()},
            )

        context = self.plans.context_hashes(plan, datasets, program)
        if grant_approval is not None:
            if approval_context is not None and context != approval_context:
                raise ApprovalRejectedError(
                    "Drawing data or standards changed after review. Review and approve again.",
                    details={"job_id": plan.job_id},
                )
            self.plans.record_approval(
                plan,
                True,
                source=grant_approval,
                validation=validation,
                requirements_passed=requirements.passed,
                context=context,
            )
        self.plans.check_approval(plan, context=context)
        self.plans.check_approval(plan)

        # Execution-critical constraints are re-checked here, immediately before
        # the mutation, so nothing that happened between approval and now can
        # let an invalid plan through.
        recheck = self.plans.validate(plan)
        if not recheck.passed:
            raise DrawingValidationError(
                "The plan no longer validates at the point of execution; nothing was drawn.",
                details={
                    "job_id": plan.job_id,
                    "problems": [f"[{i.code}] {i.message}" for i in recheck.errors[:20]],
                },
            )

        adapter = DryRunAdapter(self.settings) if dry_run else AutoCadAdapter(self.settings)

        try:
            outcome = adapter.execute(
                program,
                job_dir=str(job_dir),
                dwg_name=plan.output.dwg_name,
                template=plan.output.template,
            )
        except Exception as raw:
            exc = (
                raw
                if isinstance(raw, CadAutomationError)
                else CadAutomationError(
                    f"Unexpected {type(raw).__name__} during CAD execution: {raw}",
                    details={"exception_type": type(raw).__name__},
                )
            )
            report = ExecutionReport(
                job_id=plan.job_id,
                plan_hash=plan.plan_hash(),
                plan_schema_version=plan.schema_version,
                status="error",
                executor=adapter.name,
                started_at=started,
                finished_at=utc_now(),
                total_time_ms=int((time.perf_counter() - t0) * 1000),
                primitives_total=len(program.primitives),
                plan_valid=True,
                requirements_passed=requirements.passed,
                cad_verified=False,
                uncertain_completion=isinstance(raw, UncertainCompletionError),
                job_timings_ms=timings,
                versions=dict(VERSIONS),
                error=exc.to_dict(),
            )
            self._write_report(report, job_dir)
            log.error("execution failed: %s", exc.message, extra={"data": exc.to_dict()})
            raise exc from raw

        succeeded = sum(1 for r in outcome.results if r.status == "success")
        failed = len(outcome.results) - succeeded

        if failed == 0 and outcome.verification.passed:
            status = "success"
        elif succeeded == 0:
            status = "error"
        else:
            status = "partial"

        timings.update(outcome.phase_times_ms)
        timings["total_execution"] = int((time.perf_counter() - t0) * 1000)

        report = ExecutionReport(
            job_id=plan.job_id,
            plan_hash=plan.plan_hash(),
            plan_schema_version=plan.schema_version,
            status=status,
            executor=outcome.executor,
            drawing_path=outcome.drawing_path,
            started_at=started,
            finished_at=utc_now(),
            total_time_ms=int((time.perf_counter() - t0) * 1000),
            phase_times_ms=outcome.phase_times_ms,
            primitives_total=len(program.primitives),
            primitives_succeeded=succeeded,
            primitives_failed=failed,
            entities_created=sum(len(r.entities) for r in outcome.results),
            verification=outcome.verification,
            plan_valid=validation.passed,
            requirements_passed=requirements.passed,
            cad_verified=outcome.verification.cad_verified,
            annotation_complete=_annotation_complete(requirements),
            standards_compliant=not [
                i for i in validation.warnings if i.code.startswith("TEXT_")
            ],
            job_timings_ms=timings,
            versions={**VERSIONS, "model": plan.planner.model or "-"},
            results=outcome.results,
        )
        self._write_report(report, job_dir)
        log.info(
            "job %s outcome=%s: %d/%d primitives, %d entities, "
            "plan_valid=%s requirements=%s cad_verified=%s",
            plan.job_id, report.outcome, succeeded, len(program.primitives),
            report.entities_created, report.plan_valid,
            report.requirements_passed, report.cad_verified,
        )
        return report

    def _write_report(self, report: ExecutionReport, job_dir: Path) -> Path:
        path = job_dir / REPORT_FILENAME
        path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        return path


def _annotation_complete(requirements: RequirementReport) -> bool | None:
    """Completeness of annotation requirements specifically."""
    annotation = [
        c for c in requirements.coverage if c.kind in ("annotation", "dimension")
    ]
    if not annotation:
        return None
    return all(c.status == "satisfied" for c in annotation if c.mandatory)
