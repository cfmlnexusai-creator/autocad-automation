"""Validation, execution and verification results."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from domain.models.common import RESULT_SCHEMA_VERSION


class ValidationIssue(BaseModel):
    """One problem with a plan.

    The structured fields exist so a correction round can be told exactly what
    to change -- which operation, which parameter, what was referenced and what
    was actually available. A flat sentence left the planner repeating the same
    invalid field names.
    """

    model_config = ConfigDict(extra="forbid")

    severity: Literal["error", "warning"]
    code: str
    message: str
    operation_id: str | None = None
    operation_type: str | None = None
    parameter: str | None = None
    dataset: str | None = None
    available_fields: list[str] = Field(default_factory=list)
    expected: str | None = None
    category: Literal[
        "invalid_plan",
        "unsupported_capability",
        "missing_engineering_input",
        "invalid_source_data",
        "requirement_completeness",
    ] = "invalid_plan"

    def as_feedback_line(self) -> str:
        parts = [f"[{self.code}]"]
        if self.operation_id:
            parts.append(f"operation {self.operation_id}")
        if self.operation_type:
            parts.append(f"({self.operation_type})")
        if self.parameter:
            parts.append(f"parameter {self.parameter}")
        head = " ".join(parts)
        detail = self.message
        if self.dataset and self.available_fields:
            detail += (
                f" Dataset {self.dataset!r} has exactly these fields: "
                f"{sorted(self.available_fields)}."
            )
        if self.expected:
            detail += f" Expected: {self.expected}."
        return f"- {head}: {detail}"


class ValidationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    plan_hash: str
    passed: bool
    checks_run: list[str] = Field(default_factory=list)
    issues: list[ValidationIssue] = Field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    def as_feedback(self) -> str:
        """Rendered for the AI when a plan has to be revised.

        Errors only: warnings do not block execution, and including them
        invites the planner to churn on cosmetic points instead of fixing what
        actually failed.
        """
        lines = [i.as_feedback_line() for i in self.errors]
        categories = sorted({i.category for i in self.errors})
        if categories:
            lines.append(f"\nProblem categories: {', '.join(categories)}.")
        return "\n".join(lines)

    def signature(self) -> frozenset[tuple[str, str | None, str | None]]:
        """Identity of this failure, for detecting a correction making no progress."""
        return frozenset((i.code, i.operation_id, i.parameter) for i in self.errors)


class EntityEcho(BaseModel):
    """What AutoCAD actually created, read back from the entity itself."""

    model_config = ConfigDict(extra="forbid")

    handle: str
    entity_type: str
    layer: str
    geometry: dict[str, Any] = Field(default_factory=dict)


class OperationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str
    plan_operation_id: str | None = None
    kind: str
    status: Literal["success", "error", "skipped"]
    entities: list[EntityEcho] = Field(default_factory=list)
    execution_time_ms: int = 0
    error: str | None = None

    @property
    def entity_handles(self) -> list[str]:
        return [e.handle for e in self.entities]


class VerificationReport(BaseModel):
    """CAD geometry verification -- did AutoCAD create what the plan asked for?

    This answers only that question. Requirement completeness and plan validity
    are reported separately and must not be inferred from it.
    """

    model_config = ConfigDict(extra="forbid")

    #: "autocad_readback" means entities were read back out of a real drawing.
    #: "dry_run_echo" means nothing was drawn; the program was replayed in
    #: Python, so this proves expandability, NOT that AutoCAD drew anything.
    method: Literal["autocad_readback", "dry_run_echo"] = "autocad_readback"
    passed: bool
    entity_count_actual: int = 0
    entity_count_expected: int = 0
    expected_layer_counts: dict[str, int] = Field(default_factory=dict)
    actual_layer_counts: dict[str, int] = Field(default_factory=dict)
    layer_mismatches: dict[str, dict[str, int]] = Field(default_factory=dict)
    type_mismatches: list[dict[str, str]] = Field(default_factory=list)
    geometry_mismatches: list[dict[str, Any]] = Field(default_factory=list)
    operations_without_result: list[str] = Field(default_factory=list)
    geometry_checked: int = 0
    tolerance_mm: float = 0.001

    @property
    def cad_verified(self) -> bool:
        """True only when a real drawing was inspected and agreed with the plan."""
        return self.method == "autocad_readback" and self.passed


class ExecutionReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = RESULT_SCHEMA_VERSION
    job_id: str
    plan_hash: str
    plan_schema_version: str
    status: Literal["success", "partial", "error"]
    executor: str
    drawing_path: str | None = None
    started_at: datetime
    finished_at: datetime
    total_time_ms: int
    phase_times_ms: dict[str, int] = Field(default_factory=dict)
    primitives_total: int = 0
    primitives_succeeded: int = 0
    primitives_failed: int = 0
    entities_created: int = 0
    #: CAD geometry verification only.
    verification: VerificationReport | None = None
    #: Separate outcomes, deliberately not collapsed into one flag.
    requirements_passed: bool | None = None
    plan_valid: bool | None = None
    cad_verified: bool = False
    annotation_complete: bool | None = None
    standards_compliant: bool | None = None
    human_engineering_approval: Literal["not_performed"] = "not_performed"
    #: Set when a CAD mutation was started and its completion could not be
    #: confirmed. Such a job is never reported successful and is never retried
    #: automatically.
    uncertain_completion: bool = False
    job_timings_ms: dict[str, int] = Field(default_factory=dict)
    versions: dict[str, str] = Field(default_factory=dict)
    results: list[OperationResult] = Field(default_factory=list)
    error: dict[str, Any] | None = None

    @property
    def outcome(self) -> str:
        """One honest word for the whole job.

        ``success`` requires the plan to be valid, the requirements complete and
        AutoCAD to have drawn and verified it. Anything less is named.
        """
        if self.error or self.status == "error":
            return "error"
        if self.uncertain_completion:
            return "uncertain"
        if self.status == "partial":
            return "partial_execution"
        if self.requirements_passed is False:
            return "requirements_incomplete"
        if not self.cad_verified:
            return "not_cad_verified"
        return "success"
