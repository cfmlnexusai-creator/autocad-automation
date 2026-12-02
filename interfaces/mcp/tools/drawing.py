"""Drawing tools.

Two groups, deliberately separated:

* **Inspection** tools are read-only and work from a finished job's report.
* **Execution** tools mutate AutoCAD. They are *not* offered to the planner --
  ``PLANNING_SAFE_TOOLS`` in this package lists what the AI may call, and
  execution happens only after validation and explicit approval.
"""

from __future__ import annotations

import json
from typing import Any

import anyio

from application.services.execution_service import ExecutionService
from application.services.plan_service import PlanService
from config.settings import Settings
from domain.exceptions import CadAutomationError
from infrastructure.logging.setup import configure, get_logger

log = get_logger("mcp.drawing")

# Serialisation is handled by the cross-process lock inside the CAD adapter,
# which covers the CLI and this server alike -- a thread lock here would only
# protect one process.


def _report_path(settings: Settings, job_id: str):
    return settings.outputs_dir / job_id / "execution_report.json"


def _load_report(settings: Settings, job_id: str) -> dict | None:
    path = _report_path(settings, job_id)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def register(mcp) -> None:
    # ---------------------------------------------------------------- #
    # inspection (read-only)
    # ---------------------------------------------------------------- #

    @mcp.tool()
    def get_drawing_info(job_id: str) -> dict[str, Any]:
        """Summary of a drawing this engine produced: status, entity counts,
        layers, timings and the DWG path.

        Args:
            job_id: A job id returned by a drawing run.
        """
        settings = Settings.load()
        report = _load_report(settings, job_id)
        if report is None:
            return {"ok": False, "error": {"code": "REPORT_NOT_FOUND", "layer": "interfaces.mcp",
                                           "message": f"No execution report for {job_id}.",
                                           "details": {"expected": str(_report_path(settings, job_id))}}}
        verification = report.get("verification") or {}
        return {
            "ok": True,
            "job_id": job_id,
            "status": report.get("status"),
            "drawing_path": report.get("drawing_path"),
            "entities_created": report.get("entities_created"),
            "layers": verification.get("actual_layer_counts", {}),
            "verification_passed": verification.get("passed"),
            "phase_times_ms": report.get("phase_times_ms", {}),
            "versions": report.get("versions", {}),
        }

    @mcp.tool()
    def list_layers(job_id: str) -> dict[str, Any]:
        """Layers in a produced drawing, with the number of entities on each.

        Args:
            job_id: A job id returned by a drawing run.
        """
        settings = Settings.load()
        report = _load_report(settings, job_id)
        if report is None:
            return {"ok": False, "error": {"code": "REPORT_NOT_FOUND", "layer": "interfaces.mcp",
                                           "message": f"No execution report for {job_id}.",
                                           "details": {}}}
        counts = (report.get("verification") or {}).get("actual_layer_counts", {})
        return {"ok": True, "job_id": job_id, "layers": [
            {"name": name, "entity_count": count} for name, count in sorted(counts.items())
        ]}

    @mcp.tool()
    def get_entities(job_id: str, layer: str | None = None, limit: int = 50) -> dict[str, Any]:
        """Entities created by a drawing run, with handles and actual geometry
        read back from AutoCAD. Useful for checking what was really drawn.

        Args:
            job_id: A job id returned by a drawing run.
            layer: Optional layer filter.
            limit: Maximum number of entities to return.
        """
        settings = Settings.load()
        report = _load_report(settings, job_id)
        if report is None:
            return {"ok": False, "error": {"code": "REPORT_NOT_FOUND", "layer": "interfaces.mcp",
                                           "message": f"No execution report for {job_id}.",
                                           "details": {}}}
        entities: list[dict] = []
        for result in report.get("results", []):
            for entity in result.get("entities", []):
                if layer and entity.get("layer") != layer:
                    continue
                entities.append({**entity, "operation_id": result.get("plan_operation_id")})
                if len(entities) >= max(1, min(int(limit), 500)):
                    break
            if len(entities) >= max(1, min(int(limit), 500)):
                break
        return {"ok": True, "job_id": job_id, "count": len(entities), "entities": entities}

    # ---------------------------------------------------------------- #
    # execution (mutates AutoCAD -- never exposed to the planner)
    # ---------------------------------------------------------------- #

    @mcp.tool()
    async def execute_drawing_plan(plan_path: str, dry_run: bool = False) -> dict[str, Any]:
        """Execute a drawing plan that a person has already approved.

        There is deliberately no `approve` argument. A caller asserting its own
        authorisation is not an authorisation: execution requires a trusted
        approval record, written by the application's own approval path, whose
        hash matches this exact plan. Approve a plan with
        `python main.py execute --plan <file>`.

        No AI is involved here; the plan on disk is the single source of truth.

        Args:
            plan_path: Path to a drawing_plan.json.
            dry_run: Validate and expand the plan without opening AutoCAD.
        """
        settings = Settings.load()

        def _work() -> dict[str, Any]:
            try:
                plan = PlanService(settings).load(plan_path)
                configure(settings.logs_dir, plan.job_id, settings.log_level)
                service = ExecutionService(settings)
                validation = service.validate(plan)
                if not validation.passed:
                    return {
                        "ok": False,
                        "job_id": plan.job_id,
                        "validation_passed": False,
                        "issues": [i.model_dump() for i in validation.issues],
                    }
                # grant_approval is omitted: this tool can never create one.
                report = service.execute(plan, dry_run=dry_run)
            except CadAutomationError as exc:
                return {"ok": False, "error": exc.to_dict()}

            verification = report.verification
            return {
                "ok": report.outcome == "success",
                "outcome": report.outcome,
                "job_id": report.job_id,
                "executed": True,
                "status": report.status,
                "executor": report.executor,
                "drawing_path": report.drawing_path,
                "entities_created": report.entities_created,
                "primitives": {
                    "total": report.primitives_total,
                    "succeeded": report.primitives_succeeded,
                    "failed": report.primitives_failed,
                },
                # Reported separately: these can disagree.
                "plan_valid": report.plan_valid,
                "requirements_passed": report.requirements_passed,
                "cad_verified": report.cad_verified,
                "verification_method": verification.method if verification else None,
                "uncertain_completion": report.uncertain_completion,
                "human_engineering_approval": report.human_engineering_approval,
                "total_time_ms": report.total_time_ms,
            }

        return await anyio.to_thread.run_sync(_work)
