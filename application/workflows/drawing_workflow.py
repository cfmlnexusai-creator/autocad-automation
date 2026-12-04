"""The end-to-end drawing workflow.

    prompt + input files
        -> input validation
        -> AI planning over MCP tools
        -> deterministic validation (with one AI revision round)
        -> clarification, if the AI needs it
        -> user approval, bound to the exact plan
        -> CAD execution
        -> verification
        -> DWG + reports

Every artefact is written into the job directory as it is produced, so a job
can be inspected or replayed afterwards without re-running the AI.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from application.services.dataset_service import DatasetStore
from application.services.drafting_skills import skill_context
from application.services.pile_cap_input import prepare_pile_cap_input
from application.services.execution_service import ExecutionService
from application.services.plan_service import PlanService
from config.settings import VERSIONS, Settings
from domain.exceptions import (
    AIPlanningError,
    ApprovalRejectedError,
    CadAutomationError,
    DrawingValidationError,
    ToolOrchestrationError,
)
from domain.models import (
    DrawingPlan,
    ExecutionReport,
    PlanDraft,
    PlannerInfo,
    PlanOutput,
    RequirementReport,
    ValidationReport,
)
from domain.validators import validate_input_file
from infrastructure.ai.drawing_planner import DrawingPlanner
from infrastructure.ai.prompts import REQUIREMENT_FEEDBACK_TEMPLATE
from infrastructure.ai.requirement_checker import review as semantic_review
from infrastructure.logging.setup import get_logger


def _progress_detail(report) -> str:
    """The progress tuple in words, for a rejection message worth reading."""
    satisfied, contradictions, gaps, stated, voids = report.progress()
    return (f"satisfied {satisfied}, contradictions {-contradictions}, "
            f"gaps {-gaps}, unrealised values {-stated}, hatch voids {-voids}")


def revision_rejection(previous, candidate, current, revised) -> str | None:
    if candidate.requirements != previous.requirements:
        return "The revision changed the confirmed requirement contract."
    satisfied = {item.requirement_id for item in current.satisfied if item.mandatory}
    new_satisfied = {item.requirement_id for item in revised.satisfied if item.mandatory}
    if not satisfied <= new_satisfied:
        return f"The revision regressed mandatory requirements {sorted(satisfied - new_satisfied)}."
    if set(revised.contradictions) - set(current.contradictions):
        return "The revision introduced deterministic contradictions."
    if (new_satisfied == satisfied
            and set(revised.contradictions) == set(current.contradictions)
            and revised.signature() == current.signature()):
        return "The revision repeated the same unresolved failures."
    if revised.progress() <= current.progress():
        # Say which measure failed to improve. "Did not improve" with no
        # numbers cost a live run to diagnose when a candidate with fewer
        # faults was rejected.
        return ("The revision did not improve completeness: "
                f"{_progress_detail(current)} -> {_progress_detail(revised)}.")
    return None


log = get_logger("workflow")

ApprovalCallback = Callable[[DrawingPlan, ValidationReport, RequirementReport | None], bool]
ClarificationCallback = Callable[[list[str]], list[str]]


def new_job_id(prefix: str = "JOB") -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{stamp}-{secrets.token_hex(2)}"


@dataclass
class PlanningOutcome:
    plan: DrawingPlan
    validation: ValidationReport
    requirements: RequirementReport | None = None
    warnings: list[str] = field(default_factory=list)
    clarification_rounds: int = 0
    correction_rounds: int = 0
    timings_ms: dict[str, int] = field(default_factory=dict)


class _Stopwatch:
    """Accumulates per-stage durations for the performance report."""

    def __init__(self) -> None:
        self.timings: dict[str, int] = {}

    def time(self, name: str, action):
        import time as _time

        start = _time.perf_counter()
        try:
            return action()
        finally:
            elapsed = int((_time.perf_counter() - start) * 1000)
            self.timings[name] = self.timings.get(name, 0) + elapsed


class DrawingWorkflow:
    def __init__(self, settings: Settings, planner: DrawingPlanner) -> None:
        self.settings = settings
        self.planner = planner
        self.plans = PlanService(settings)
        self.execution = ExecutionService(settings)
        self.datasets = DatasetStore(settings.outputs_dir)

    # -- planning ---------------------------------------------------------- #

    def plan(
        self,
        prompt: str,
        input_files: list[str],
        *,
        job_id: str | None = None,
        drawing_name: str | None = None,
        on_clarification: ClarificationCallback | None = None,
    ) -> PlanningOutcome:
        job_id = job_id or new_job_id()
        job_dir = self.settings.job_dir(job_id)
        watch = _Stopwatch()

        warnings: list[str] = []
        watch.time(
            "file_inspection",
            lambda: [warnings.extend(validate_input_file(p)) for p in input_files],
        )
        self._snapshot_inputs(job_dir, prompt, input_files)
        prepare_pile_cap_input(job_id, input_files, self.datasets)

        clarifications: list[tuple[str, str]] = []
        rounds = 0

        accumulated_stats = None
        while True:
            try:
                draft, stats = watch.time(
                    "ai_planning",
                    lambda: self.planner.plan(job_id, prompt, input_files, clarifications or None),
                )
            except Exception:
                attempt = getattr(self.planner, "last_attempt_stats", {})
                if attempt:
                    if accumulated_stats is not None:
                        self._merge_stats(accumulated_stats, attempt)
                    self._write_trace(job_dir, accumulated_stats or attempt)
                raise
            if accumulated_stats is not None:
                self._merge_stats(accumulated_stats, stats)
                stats = accumulated_stats
            else:
                accumulated_stats = stats
            self._write_trace(job_dir, stats)

            if draft.requires_clarification:
                if on_clarification is None:
                    raise AIPlanningError(
                        "The request is missing information the AI will not invent.",
                        details={
                            "missing_information": draft.missing_information,
                            "questions": draft.clarification_questions,
                        },
                    )
                if rounds >= self.settings.max_clarification_turns:
                    raise AIPlanningError(
                        f"Still missing information after {rounds} clarification round(s).",
                        details={"questions": draft.clarification_questions},
                    )
                answers = watch.time(
                    "clarification_wait", lambda: on_clarification(draft.clarification_questions)
                )
                clarifications += list(zip(draft.clarification_questions, answers))
                rounds += 1
                continue
            break

        plan = self._finalise(job_id, prompt, draft, stats, drawing_name)
        self.plans.save(plan)
        validation = watch.time("plan_validation", lambda: self.plans.validate(plan))

        if not validation.passed:
            previous_signature = validation.signature()
            log.warning(
                "plan failed validation (%d error(s)); asking the planner to revise it",
                len(validation.errors),
            )
            revised, revise_stats = watch.time(
                "ai_planning",
                lambda: self.planner.revise(
                    job_id, prompt, input_files, draft, validation.as_feedback()
                ),
            )
            self._merge_stats(stats, revise_stats)
            self._write_trace(job_dir, stats)

            draft = revised
            plan = self._finalise(job_id, prompt, revised, stats, drawing_name)
            self.plans.save(plan)
            validation = watch.time("plan_validation", lambda: self.plans.validate(plan))

            # A revision that returns the same errors is not going to converge.
            # Stop and name the underlying problem rather than paying for more
            # rounds of the same mistake.
            if not validation.passed and validation.signature() == previous_signature:
                raise CadAutomationError(
                    "The planner returned the same validation errors after being "
                    "corrected; it is not making progress. This usually means the "
                    "request needs a CAD capability the engine does not have, or "
                    "source data that is not present.",
                    details={
                        "job_id": job_id,
                        "repeated_errors": [
                            i.as_feedback_line() for i in validation.errors[:10]
                        ],
                        "categories": sorted({i.category for i in validation.errors}),
                    },
                )

        # --- requirement completeness, with bounded AI correction --------- #
        requirements = None
        corrections = 0
        if validation.passed:
            requirements = watch.time(
                "requirement_verification", lambda: self.execution.check_requirements(plan)
            )

            # A stated value that nothing drawn expresses is as correctable as a
            # coverage gap, and leaving it out of this condition meant the one
            # finding that caught a wrong-sized drawing never got a round.
            # Correction is bounded, but surrendering while it is still
            # converging wastes the rounds already paid for. A round that
            # strictly improves the report buys another, up to a hard ceiling.
            previous_progress = None
            while (
                not requirements.passed
                and (requirements.gaps or requirements.contradictions
                     or requirements.stated_values or requirements.hatch_voids)
                and (corrections < self.settings.max_requirement_corrections
                     or (previous_progress is not None
                         and requirements.progress() > previous_progress
                         and corrections < self.settings.max_correction_ceiling))
            ):
                previous_progress = requirements.progress()
                feedback = requirements.as_feedback()
                log.warning("Plan incomplete (round %d):\n%s", corrections + 1, feedback)
                if any(table.get("overflow") for table in requirements.table_integrity):
                    # The permitted fitting options have already been exhausted.
                    break
                corrections += 1
                try:
                    revised, revise_stats = watch.time(
                        "ai_planning",
                        lambda: self.planner.revise(
                            job_id, prompt, input_files, draft,
                            REQUIREMENT_FEEDBACK_TEMPLATE.format(gaps=feedback),
                        ),
                    )
                except (AIPlanningError, ToolOrchestrationError) as exc:
                    attempt = getattr(self.planner, "last_attempt_stats", {})
                    if attempt:
                        self._merge_stats(stats, attempt)
                        self._write_trace(job_dir, stats)
                    log.warning("Correction stopped: %s", exc.message)
                    break
                self._merge_stats(stats, revise_stats)
                self._write_trace(job_dir, stats)

                candidate = self._finalise(job_id, prompt, revised, stats, drawing_name)
                candidate_validation = self.plans.validate(candidate, persist=False)
                if not candidate_validation.passed:
                    log.warning("Revision rejected: %s", candidate_validation.as_feedback())
                    break
                candidate_requirements = self.execution.check_requirements(candidate, persist=False)
                rejection = revision_rejection(plan, candidate, requirements, candidate_requirements)
                if rejection:
                    log.warning("Revision rejected: %s\n%s", rejection,
                                candidate_requirements.as_feedback())
                    break

                draft, plan, validation, requirements = (
                    revised, candidate, candidate_validation, candidate_requirements
                )
                self.plans.save(plan)
                self.plans.validate(plan)
                self.execution.save_requirement_report(plan, requirements)

            # Whatever arithmetic could not settle gets a labelled semantic pass.
            if (requirements.unverifiable and not requirements.contradictions
                    and self.settings.semantic_requirement_review):
                reviewed_context = self.plans.context_hashes(plan)
                requirements = watch.time(
                    "requirement_semantic_review",
                    lambda: semantic_review(self.planner.client, plan, requirements),
                )
                requirements.semantic_context = reviewed_context
                self.execution.save_requirement_report(plan, requirements)

        watch.timings["mcp_tool_execution"] = sum(
            int(call.get("duration_ms", 0)) for call in stats.get("trace", [])
        )

        return PlanningOutcome(
            plan=plan,
            validation=validation,
            requirements=requirements,
            warnings=warnings,
            clarification_rounds=rounds,
            correction_rounds=corrections,
            timings_ms=watch.timings,
        )

    @staticmethod
    def _merge_stats(stats: dict, extra: dict) -> None:
        stats["tool_calls"] = stats.get("tool_calls", 0) + extra.get("tool_calls", 0)
        stats["planning_rounds"] = stats.get("planning_rounds", 1) + 1
        stats["trace"] = stats.get("trace", []) + extra.get("trace", [])
        stats["planning_duration_s"] = round(
            float(stats.get("planning_duration_s") or 0)
            + float(extra.get("planning_duration_s") or 0), 2
        )
        for key in ("prompt_tokens", "completion_tokens", "cached_tokens", "api_calls"):
            if key in extra:
                stats[key] = extra[key]
        if "estimated_cost_usd" in extra:
            stats["estimated_cost_usd"] = extra["estimated_cost_usd"]

    # -- planning + execution ---------------------------------------------- #

    def run(
        self,
        prompt: str,
        input_files: list[str],
        *,
        job_id: str | None = None,
        drawing_name: str | None = None,
        dry_run: bool = False,
        approve: ApprovalCallback | None = None,
        auto_approve: bool = False,
        on_clarification: ClarificationCallback | None = None,
    ) -> tuple[DrawingPlan, ExecutionReport]:
        outcome = self.plan(
            prompt,
            input_files,
            job_id=job_id,
            drawing_name=drawing_name,
            on_clarification=on_clarification,
        )
        plan, validation = outcome.plan, outcome.validation

        if not validation.passed:
            raise CadAutomationError(
                f"{len(validation.errors)} validation error(s) remain after revision; "
                "nothing was drawn.",
                details={
                    "job_id": plan.job_id,
                    "problems": [f"[{i.code}] {i.message}" for i in validation.errors[:20]],
                },
            )

        if outcome.requirements is None or not outcome.requirements.passed:
            raise DrawingValidationError(
                "Mandatory drawing requirements remain unresolved.",
                details={"job_id": plan.job_id, "problems": (
                    outcome.requirements.as_feedback() if outcome.requirements else "No requirement report."
                )},
            )

        import time as _time

        wait_started = _time.perf_counter()
        approval_context = self.plans.context_hashes(plan)
        if auto_approve:
            approved, source = True, "cli_flag"
        elif approve is not None:
            approved, source = approve(plan, validation, outcome.requirements), "cli_interactive"
        else:
            approved, source = False, "cli_interactive"
        outcome.timings_ms["approval_wait"] = int((_time.perf_counter() - wait_started) * 1000)

        if not approved:
            self.plans.record_approval(
                plan, False, source=source, validation=validation,
                requirements_passed=outcome.requirements.passed if outcome.requirements else None,
            )
            raise ApprovalRejectedError(
                "The plan was not approved; nothing was drawn.", details={"job_id": plan.job_id}
            )

        report = self.execution.execute(
            plan,
            dry_run=dry_run,
            grant_approval=source,
            approval_context=approval_context,
            timings=outcome.timings_ms,
        )
        return plan, report

    # -- helpers ------------------------------------------------------------ #

    def _finalise(
        self,
        job_id: str,
        prompt: str,
        draft: PlanDraft,
        stats: dict,
        drawing_name: str | None,
    ) -> DrawingPlan:
        """Attach the fields the application owns, not the model."""
        name = drawing_name or draft.drawing_name
        safe = "".join(c if c.isalnum() or c in "-_" else "-" for c in name).strip("-")[:40]
        return DrawingPlan(
            job_id=job_id,
            drawing_name=name,
            units=draft.units,
            standards_version=VERSIONS["standards"],
            source_files=draft.source_files,
            datasets=draft.datasets or self.datasets.names(job_id),
            requirements=draft.requirements,
            operations=draft.operations,
            missing_information=draft.missing_information,
            assumptions=draft.assumptions,
            requires_clarification=draft.requires_clarification,
            clarification_questions=draft.clarification_questions,
            user_prompt=prompt,
            planner=PlannerInfo(
                mode="openai",
                model=stats.get("model"),
                prompt_version=stats.get("prompt_version", VERSIONS["prompt"]),
                tool_schema_version=stats.get("tool_schema_version", VERSIONS["tool_schema"]),
                tool_calls=int(stats.get("tool_calls", 0)),
                planning_rounds=int(stats.get("planning_rounds", 1)),
                prompt_tokens=int(stats.get("prompt_tokens", 0)),
                completion_tokens=int(stats.get("completion_tokens", 0)),
                estimated_cost_usd=float(stats.get("estimated_cost_usd", 0.0)),
                drafting_skills=skill_context(prompt)[1],
            ),
            output=PlanOutput(dwg_name=f"{safe or 'drawing'}-{job_id}.dwg"),
        )

    def _snapshot_inputs(self, job_dir: Path, prompt: str, input_files: list[str]) -> None:
        (job_dir / "user_requirements.json").write_text(
            json.dumps(
                {
                    "prompt": prompt,
                    "input_files": [str(f) for f in input_files],
                    "requested_at": datetime.now(timezone.utc).isoformat(),
                    "versions": VERSIONS,
                    "drafting_skills": skill_context(prompt)[1],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        snapshot = []
        for path in input_files:
            file = Path(path)
            snapshot.append(
                {
                    "path": str(file.resolve()),
                    "name": file.name,
                    "size_bytes": file.stat().st_size if file.is_file() else None,
                    "modified": (
                        datetime.fromtimestamp(file.stat().st_mtime, timezone.utc).isoformat()
                        if file.is_file()
                        else None
                    ),
                }
            )
        (job_dir / "input_snapshot.json").write_text(
            json.dumps({"files": snapshot}, indent=2), encoding="utf-8"
        )

    def _write_trace(self, job_dir: Path, stats: dict) -> None:
        (job_dir / "ai_tool_trace.json").write_text(
            json.dumps(
                {
                    "model": stats.get("model"),
                    "prompt_version": stats.get("prompt_version"),
                    "tool_schema_version": stats.get("tool_schema_version"),
                    "tool_calls": stats.get("tool_calls"),
                    "planning_rounds": stats.get("planning_rounds"),
                    "planning_duration_s": stats.get("planning_duration_s"),
                    "api_calls": stats.get("api_calls"),
                    "prompt_tokens": stats.get("prompt_tokens"),
                    "cached_tokens": stats.get("cached_tokens"),
                    "completion_tokens": stats.get("completion_tokens"),
                    "estimated_cost_usd": stats.get("estimated_cost_usd"),
                    "calls": stats.get("trace", []),
                },
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
