"""CAD adapters. Both execute an ExecutionProgram -- a flat list of primitives.

Neither adapter knows what kind of drawing it is producing. Adding a CAD
capability means adding a primitive kind and an AutoLISP function, not touching
this file.

* ``AutoCadAdapter``  -- desktop AutoCAD over COM, drawing via AutoLISP.
* ``DryRunAdapter``   -- no AutoCAD; replays the program in Python so the whole
  pipeline can be developed and demonstrated on any machine.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from config.settings import Settings
from domain.exceptions import (
    AutoCADConnectionError,
    AutoLISPExecutionError,
    SecurityConfigurationError,
    UncertainCompletionError,
)
from domain.models import (
    ENTITIES_PER_PRIMITIVE,
    EXPECTED_ENTITY_TYPE,
    EntityEcho,
    ExecutionProgram,
    OperationResult,
    VerificationReport,
)
from infrastructure.autocad.connection import AutoCadConnection
from infrastructure.autocad.document_manager import DocumentManager
from infrastructure.autocad.execution_lock import cad_execution
from infrastructure.autocad.drawing_verifier import verify
from infrastructure.autocad.executor import (
    lisp_path,
    wait_for_response,
    write_driver,
    write_request,
)
from infrastructure.logging.setup import get_logger

log = get_logger("autocad.adapter")


@dataclass
class CadExecutionOutcome:
    results: list[OperationResult]
    drawing_path: str | None
    verification: VerificationReport
    executor: str
    phase_times_ms: dict[str, int] = field(default_factory=dict)


class AutoCadAdapter:
    name = "autocad_com"

    def __init__(self, settings: Settings, connection: AutoCadConnection | None = None) -> None:
        self.settings = settings
        self.connection = connection or AutoCadConnection(
            progid=settings.autocad_progid, visible=settings.autocad_visible
        )
        self.documents = DocumentManager(self.connection)

    def execute(
        self, program: ExecutionProgram, job_dir: str, dwg_name: str, template: str | None = None
    ) -> CadExecutionOutcome:
        work = Path(job_dir)
        request_path = work / "request.lsp"
        response_path = work / "response.json"
        driver_path = self.settings.lisp_run_dir / f"driver-{program.job_id}.lsp"

        timings: dict[str, int] = {}

        def phase(name: str, action):
            t0 = time.perf_counter()
            try:
                return action()
            finally:
                timings[name] = int((time.perf_counter() - t0) * 1000)
                log.info("phase %s took %d ms", name, timings[name])

        # Every CAD mutation path goes through this one lock, CLI and MCP alike.
        with cad_execution(
            self.settings.lock_dir, program.job_id, timeout_s=self.settings.lock_timeout_s
        ) as marker:
            try:
                return self._execute_locked(
                    program, work, request_path, response_path, driver_path,
                    dwg_name, template, phase, timings, marker,
                )
            finally:
                if self.settings.cleanup_driver_files:
                    driver_path.unlink(missing_ok=True)

    def _execute_locked(
        self, program, work, request_path, response_path, driver_path,
        dwg_name, template, phase, timings, marker,
    ) -> CadExecutionOutcome:
        phase("write_request", lambda: write_request(program, request_path))
        write_driver(
            driver_path=driver_path,
            autolisp_dir=self.settings.autolisp_dir,
            request_path=request_path,
            response_path=response_path,
            reload_library=self.settings.autolisp_reload,
        )
        response_path.unlink(missing_ok=True)
        Path(str(response_path) + ".tmp").unlink(missing_ok=True)

        phase("autocad_connection", self._check_security)

        working = phase(
            "open_document",
            lambda: self.documents.open_working_document(
                template or self.settings.autocad_template
            ),
        )

        # Explicit document identity: the LISP runner acts on whatever document
        # is current, so confirm ours is before handing it a mutation.
        active = self.connection.active_document_name()
        if active != working.name:
            raise AutoCADConnectionError(
                "The working document is not the active document; refusing to draw.",
                details={"expected": working.name, "active": active},
            )

        marker.set(document=working.name, request_path=str(request_path))
        try:
            phase(
                "autolisp_execution",
                lambda: self.connection.send_lisp(
                    working.document, f'(load "{lisp_path(driver_path)}")'
                ),
            )
            raw = phase(
                "await_response",
                lambda: wait_for_response(
                    response_path,
                    timeout_s=self.settings.execution_timeout_s,
                    poll_interval_s=self.settings.poll_interval_s,
                ),
            )
        except Exception as exc:
            # The command was sent; we do not know how much of it ran. Leave the
            # marker in place so nothing retries it blindly, and never save or
            # publish the half-drawn document.
            raise UncertainCompletionError(
                "A drawing command was sent to AutoCAD but its completion could not "
                "be confirmed. The drawing was NOT saved and will NOT be retried "
                f"automatically. Underlying problem: {exc}",
                details={
                    "job_id": program.job_id,
                    "document": working.name,
                    "marker": str(marker.path),
                    "underlying": type(exc).__name__,
                },
            ) from exc

        marker.clear()

        if raw.get("error"):
            raise AutoLISPExecutionError(
                str(raw["error"].get("message", "AutoLISP runner aborted.")),
                details=raw["error"],
            )

        results = _parse_results(raw)
        verification = phase(
            "drawing_verification",
            lambda: verify(
                program, results, raw.get("verification", {}),
                tolerance=self.settings.geometry_tolerance_mm,
            ),
        )

        destination = work / dwg_name
        if not verification.passed or any(result.status != "success" for result in results):
            destination = work / "unverified" / dwg_name
            destination.parent.mkdir(parents=True, exist_ok=True)
        saved = phase("dwg_saving", lambda: self.documents.save(working, destination))
        if self.settings.autocad_close_after_save:
            phase("close_document", lambda: self.documents.close(working))

        return CadExecutionOutcome(
            results=results,
            drawing_path=saved,
            verification=verification,
            executor=self.name,
            phase_times_ms=timings,
        )

    def _check_security(self) -> None:
        """Fail fast and explain, rather than hanging on a modal dialog.

        The AutoLISP folder has to be trusted for SECURELOAD to let the driver
        load without a prompt. This never changes the setting -- that is the
        ``trust-path`` command's job, and only with the user's say-so.
        """
        state = self.connection.security_state(self.settings.autolisp_dir)
        if not state.get("readable"):
            log.warning("could not read AutoCAD security settings; continuing")
            return
        secureload = state.get("secureload")
        if state.get("path_is_trusted") or secureload == 0:
            return
        raise SecurityConfigurationError(
            "AutoCAD would block this job with a modal security prompt: the "
            f"AutoLISP folder is not in TRUSTEDPATHS and SECURELOAD is {secureload}. "
            "Run 'python main.py trust-path' to authorise that one folder, or add "
            f"{state.get('wanted_entry')} to Options > Files > Trusted Locations yourself.",
            details={
                "autolisp_dir": str(self.settings.autolisp_dir),
                "secureload": secureload,
                "trusted_paths": state.get("trusted_paths", []),
            },
        )


def _parse_results(raw: dict) -> list[OperationResult]:
    results: list[OperationResult] = []
    for item in raw.get("results", []):
        entities = [
            EntityEcho(
                handle=str(e.get("handle", "")),
                entity_type=str(e.get("entity_type", "")),
                layer=str(e.get("layer", "")),
                geometry=e.get("geometry") or {},
            )
            for e in item.get("entities", [])
        ]
        operation_id = str(item.get("operation_id", ""))
        results.append(
            OperationResult(
                operation_id=operation_id,
                plan_operation_id=operation_id.split("#")[0] or None,
                kind=str(item.get("kind", "")),
                status=item.get("status", "error"),
                entities=entities,
                execution_time_ms=int(item.get("execution_time_ms") or 0),
                error=item.get("error"),
            )
        )
    return results


class DryRunAdapter:
    """Replays a program without AutoCAD, echoing exactly what was asked for.

    Verification therefore always passes in a dry run -- it proves the plan is
    internally consistent and expandable, not that AutoCAD drew it.
    """

    name = "dry_run"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def execute(
        self, program: ExecutionProgram, job_dir: str, dwg_name: str, template: str | None = None
    ) -> CadExecutionOutcome:
        work = Path(job_dir)
        write_request(program, work / "request.lsp")

        results: list[OperationResult] = []
        handle = 0x200
        layer_counts: dict[str, int] = {}

        for primitive in program.primitives:
            start = time.perf_counter()
            entities = []
            if ENTITIES_PER_PRIMITIVE.get(primitive.kind, 0):
                handle += 1
                entities.append(
                    EntityEcho(
                        handle=format(handle, "X"),
                        entity_type=EXPECTED_ENTITY_TYPE.get(primitive.kind, "UNKNOWN"),
                        layer=primitive.layer or "0",
                        geometry=_echo_geometry(
                            primitive.kind, primitive.params, primitive.derivation
                        ),
                    )
                )
                if primitive.layer:
                    layer_counts[primitive.layer] = layer_counts.get(primitive.layer, 0) + 1
            elif primitive.kind == "create_layer":
                layer_counts.setdefault(str(primitive.params.get("name", "")), 0)

            results.append(
                OperationResult(
                    operation_id=primitive.id,
                    plan_operation_id=primitive.plan_operation_id,
                    kind=primitive.kind,
                    status="success",
                    entities=entities,
                    execution_time_ms=int((time.perf_counter() - start) * 1000),
                )
            )

        verification = verify(
            program,
            results,
            {"entity_count": sum(layer_counts.values()), "layers": layer_counts},
            tolerance=self.settings.geometry_tolerance_mm,
            method="dry_run_echo",
        )
        return CadExecutionOutcome(
            results=results,
            drawing_path=None,
            verification=verification,
            executor=self.name,
            phase_times_ms={},
        )


def _echo_geometry(kind: str, params: dict, derivation: dict | None = None) -> dict:
    """Mirror what AutoLISP would report, so verification exercises the same code."""
    if kind == "draw_line":
        return {"start": params["start"][:2], "end": params["end"][:2]}
    if kind == "add_leader":
        return {"points": [p[:2] for p in params["points"]]}
    if kind in ("draw_polyline", "draw_rectangle"):
        geometry = {"points": [p[:2] for p in params["points"]], "closed": bool(params.get("closed"))}
        if "bulges" in params:
            geometry["bulges"] = params["bulges"]
        return geometry
    if kind == "draw_circle":
        return {"center": params["center"][:2], "radius": params["radius"]}
    if kind == "draw_arc":
        return {
            "center": params["center"][:2],
            "radius": params["radius"],
            "start_angle": params["start_angle"],
            "end_angle": params["end_angle"],
        }
    if kind == "add_text":
        return {
            "position": params["position"][:2],
            "text": params["text"],
            "height": params["height"],
            "rotation": params.get("rotation", 0.0),
            "width_factor": params.get("width_factor", 1.0),
        }
    if kind == "add_dimension":
        import math

        return {
            "measurement": math.dist(params["start"][:2], params["end"][:2]),
            "definition_point": params["dim_line"][:2],
            "kind": params.get("kind", "aligned"),
        }
    if kind == "draw_ellipse":
        return {
            "center": params["center"][:2],
            "major_axis": params["major_axis"][:2],
            "ratio": params["ratio"],
            "start_param": params["start_param"],
            "end_param": params["end_param"],
        }
    if kind == "add_mtext":
        from infrastructure.autocad.drawing_verifier import ATTACHMENT_CODES

        return {
            "position": params["position"][:2],
            "text": params["text"],
            "height": params["height"],
            "width": params["width"],
            "attachment": ATTACHMENT_CODES[params.get("attachment", "top_left")],
            "rotation": params.get("rotation", 0.0),
        }
    if kind == "add_hatch":
        from domain.geometry import polygon_area

        return {
            "pattern": params["pattern"],
            "scale": params["scale"],
            "angle": params.get("angle", 0.0),
            "loops": 1 + len(params.get("islands") or []),
            "area": polygon_area(params["points"]) - sum(
                polygon_area(island) for island in params.get("islands") or []
            ),
        }
    if kind in (
        "add_radial_dimension", "add_angular_dimension", "add_ordinate_dimension"
    ):
        # A dry run cannot measure anything, so it echoes the value Python
        # predicted. That checks the plan is self-consistent and nothing more;
        # only a live readback is evidence the dimension measures it.
        return {
            "measurement": (derivation or {}).get("expected_measurement"),
            "kind": params.get("kind", kind.replace("add_", "").replace("_dimension", "")),
        }
    if kind == "insert_block":
        return {
            "name": params["name"],
            "position": params["position"][:2],
            "x_scale": params["x_scale"],
            "y_scale": params["y_scale"],
            "rotation": params.get("rotation", 0.0),
            "attributes": [
                {"tag": tag, "value": value}
                for tag, value in params.get("attributes") or []
            ],
        }
    return {}
