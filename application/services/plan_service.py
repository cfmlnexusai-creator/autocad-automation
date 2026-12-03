"""Plan persistence, validation and approval binding."""

from __future__ import annotations

import getpass
import hashlib
import json
from pathlib import Path

from application.services.dataset_service import DatasetStore
from config.settings import Settings
from domain.exceptions import ApprovalRejectedError, DrawingValidationError
from domain.models import (
    Approval, ApprovalSource, DrawingPlan, ExecutionProgram, NormalizedDataset,
    ValidationReport, utc_now,
)
from domain.operations import expand_plan
from domain.validators import validate_plan
from infrastructure.logging.setup import get_logger

log = get_logger("plan_service")

PLAN_FILENAME = "drawing_plan.json"
VALIDATION_FILENAME = "validation_report.json"
APPROVAL_FILENAME = "approval.json"

#: Only the application's own approval path may authorise a drawing. An MCP
#: caller passing a flag is not an approval, and neither is the AI planner.
TRUSTED_APPROVAL_SOURCES = frozenset({"cli_interactive", "cli_flag", "replay_confirmed"})


class PlanService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.datasets = DatasetStore(settings.outputs_dir)

    # -- persistence ------------------------------------------------------ #

    def save(self, plan: DrawingPlan) -> Path:
        path = self.settings.job_dir(plan.job_id) / PLAN_FILENAME
        path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
        log.info("plan saved -> %s (hash %s)", path, plan.plan_hash())
        return path

    def load(self, path: str | Path) -> DrawingPlan:
        file = Path(path)
        if not file.is_file():
            raise DrawingValidationError("Plan file not found.", details={"path": str(file)})
        try:
            return DrawingPlan.model_validate_json(file.read_text(encoding="utf-8"))
        except Exception as exc:
            raise DrawingValidationError(
                f"Plan file is not a valid drawing plan: {exc}", details={"path": str(file)}
            ) from exc

    # -- validation -------------------------------------------------------- #

    def validate(
        self, plan: DrawingPlan, datasets: dict[str, NormalizedDataset] | None = None,
        *, persist: bool = True,
    ) -> ValidationReport:
        if datasets is None:
            datasets = self.datasets.load_all(plan.job_id, plan.datasets or None)
        report = validate_plan(plan, datasets, self.settings.standards())
        if persist:
            path = self.settings.job_dir(plan.job_id) / VALIDATION_FILENAME
            path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        log.info(
            "validation %s: %d error(s), %d warning(s)",
            "passed" if report.passed else "FAILED",
            len(report.errors),
            len(report.warnings),
        )
        return report

    # -- approval ----------------------------------------------------------- #

    def context_hashes(
        self, plan: DrawingPlan, datasets: dict[str, NormalizedDataset] | None = None,
        program: ExecutionProgram | None = None,
    ) -> dict[str, str | None]:
        """Hash everything execution depends on, not just the plan.

        A plan hash alone is not enough: the same plan over edited datasets
        draws different geometry.
        """
        if datasets is None:
            datasets = self.datasets.load_all(plan.job_id, plan.datasets or None)
        dataset_blob = json.dumps(
            {name: d.model_dump(mode="json") for name, d in sorted(datasets.items())},
            sort_keys=True, separators=(",", ":"), default=str,
        )
        dataset_hash = hashlib.sha256(dataset_blob.encode("utf-8")).hexdigest()[:32]

        program_hash = None
        try:
            if program is None:
                program = expand_plan(plan, datasets, self.settings.standards())
            program_blob = json.dumps(
                [p.model_dump(mode="json") for p in program.primitives],
                sort_keys=True, separators=(",", ":"), default=str,
            )
            program_hash = hashlib.sha256(program_blob.encode("utf-8")).hexdigest()[:32]
        except Exception as exc:  # an unexpandable plan fails later, loudly
            log.warning("could not hash the execution program: %s", exc)

        standards = self.settings.standards()
        standards_blob = json.dumps(standards, sort_keys=True, separators=(",", ":"))
        return {
            "dataset_hash": dataset_hash,
            "program_hash": program_hash,
            "standards_version": str(standards.get("version", "")) or None,
            "standards_hash": hashlib.sha256(standards_blob.encode("utf-8")).hexdigest()[:32],
        }

    def record_approval(
        self,
        plan: DrawingPlan,
        approved: bool,
        *,
        source: ApprovalSource,
        validation: ValidationReport,
        requirements_passed: bool | None = None,
        note: str | None = None,
        context: dict[str, str | None] | None = None,
    ) -> Approval:
        """Write the trusted approval record.

        Only the application's own approval path calls this. The validation
        result the approver saw is captured with it, so an approval cannot later
        be paired with a different verdict.
        """
        approval = Approval(
            job_id=plan.job_id,
            plan_hash=plan.plan_hash(),
            **(context if context is not None else self.context_hashes(plan)),
            approved=approved,
            validation_passed=validation.passed,
            validation_hash=validation.plan_hash,
            requirements_passed=requirements_passed,
            source=source,
            approved_by=getpass.getuser(),
            note=note,
        )
        path = self.settings.job_dir(plan.job_id) / APPROVAL_FILENAME
        path.write_text(approval.model_dump_json(indent=2), encoding="utf-8")
        log.info(
            "approval recorded: job=%s hash=%s source=%s approved=%s",
            plan.job_id, approval.plan_hash, source, approved,
        )
        return approval

    def check_approval(
        self, plan: DrawingPlan, max_age_s: float | None = None,
        *, context: dict[str, str | None] | None = None,
    ) -> Approval:
        """Authorise execution, or refuse with the reason.

        Every one of these must hold, or nothing is drawn: the record exists, it
        approves rather than rejects, it was written by a trusted source, its
        hash is the hash of the plan about to run, the validation it recorded
        passed, and it is not stale.
        """
        job_id = plan.job_id
        path = self.settings.job_dir(job_id) / APPROVAL_FILENAME
        if not path.is_file():
            raise ApprovalRejectedError(
                "This plan has no approval record; nothing will be drawn. Approve it "
                "with 'python main.py execute --plan <file>' and answer the prompt.",
                details={"job_id": job_id, "expected": str(path)},
            )
        try:
            approval = Approval.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except Exception as exc:
            raise ApprovalRejectedError(
                f"The approval record is unreadable or malformed: {exc}",
                details={"job_id": job_id, "path": str(path)},
            ) from exc

        if not approval.approved:
            raise ApprovalRejectedError(
                "The plan was explicitly rejected; nothing was drawn.",
                details={"job_id": job_id},
            )
        if approval.job_id != job_id:
            raise ApprovalRejectedError(
                "The approval record belongs to a different job.",
                details={"job_id": job_id, "approval_job_id": approval.job_id},
            )
        if approval.source not in TRUSTED_APPROVAL_SOURCES:
            raise ApprovalRejectedError(
                f"Approval source {approval.source!r} is not trusted to authorise drawing.",
                details={"job_id": job_id, "trusted": sorted(TRUSTED_APPROVAL_SOURCES)},
            )
        if approval.plan_hash != plan.plan_hash():
            raise ApprovalRejectedError(
                "The plan changed after it was approved. Review and approve it again.",
                details={
                    "job_id": job_id,
                    "approved_hash": approval.plan_hash,
                    "current_hash": plan.plan_hash(),
                },
            )
        if not approval.validation_passed:
            raise ApprovalRejectedError(
                "The approval was recorded against a plan that failed validation.",
                details={"job_id": job_id},
            )

        # The plan can be unchanged while the data under it is not.
        current = context if context is not None else self.context_hashes(plan)
        for field, label in (
            ("dataset_hash", "normalised datasets"),
            ("program_hash", "expanded execution program"),
            ("standards_version", "drawing standards"),
            ("standards_hash", "drawing standards contents"),
        ):
            approved_value = getattr(approval, field)
            if approved_value is None or approved_value != current[field]:
                raise ApprovalRejectedError(
                    f"The {label} changed after this plan was approved. Review and "
                    "approve it again.",
                    details={
                        "job_id": job_id,
                        "field": field,
                        "approved": approved_value,
                        "current": current[field],
                    },
                )

        age = (utc_now() - approval.approved_at).total_seconds()
        limit = self.settings.approval_max_age_s if max_age_s is None else max_age_s
        if limit and age > limit:
            raise ApprovalRejectedError(
                f"The approval is {age / 3600:.1f} hours old, beyond the "
                f"{limit / 3600:.1f} hour limit. Approve it again.",
                details={"job_id": job_id, "approved_at": approval.approved_at.isoformat()},
            )
        return approval
