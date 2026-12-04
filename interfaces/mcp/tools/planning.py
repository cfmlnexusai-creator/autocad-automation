"""Planning tools: capability discovery, standards and plan validation.

These let the AI check its own work before submitting, and they are the
mechanism by which a newly added CAD capability becomes discoverable without
any change to the orchestrator.
"""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from application.services.dataset_service import DatasetStore
from config.settings import VERSIONS, Settings
from domain.models import (
    DATA_DRIVEN_OPERATIONS,
    SUPPORTED_OPERATIONS,
    DrawingPlan,
    PlanDraft,
    PlannerInfo,
    PlanOutput,
    operation_schemas,
)
from domain.operations import expand_plan
from domain.validators import validate_plan, verify_requirements
from domain.validators.invariants import INVARIANTS
from infrastructure.logging.setup import get_logger

log = get_logger("mcp.planning")

NOT_IMPLEMENTED = {
    "set_entity_properties": "Per-entity property overrides are not supported; set "
                             "colour, linetype and lineweight through the entity's layer.",
    "draw_spline": "Splines are not supported. Use draw_polyline with per-segment "
                   "bulges for a curved path, or draw_arc for a single sweep.",
    "trim_and_extend": "Trimming and extending existing geometry is not supported. "
                       "Compute the intersection with calculate_intersection and "
                       "draw the geometry to its final extent.",
    "paper_space_layouts": "Sheet layouts and viewports are not yet exposed as "
                           "operations; drawings are produced in model space.",
}


#: Fields every operation shares; omitted from the per-operation summary.
COMMON_FIELDS = {"id", "type", "depends_on", "source", "comment"}


def _summarise(name: str, schema: dict) -> dict[str, Any]:
    """One compact line per operation instead of a full JSON Schema.

    The full schemas total about 12 KB, which is large enough to be truncated
    on its way back to the model -- and an operation the model never sees is an
    operation it never uses.
    """
    properties = schema.get("properties", {})
    required = set(schema.get("required", []))
    fields = [f for f in properties if f not in COMMON_FIELDS]
    return {
        "name": name,
        "summary": (schema.get("description") or "").split("\n")[0][:160],
        "required": [f for f in fields if f in required],
        "optional": [f for f in fields if f not in required],
    }


def register(mcp) -> None:
    @mcp.tool()
    def get_supported_operations(operation: str | None = None) -> dict[str, Any]:
        """List the CAD operations you may use.

        Returns a compact field summary for every operation. Pass `operation`
        to get the full JSON schema for just that one; the submit_drawing_plan
        tool already carries the complete schemas, so you rarely need to.

        Anything not listed here is unsupported. Do not invent operation types.

        Args:
            operation: Optional operation name to get the full schema for.
        """
        schemas = operation_schemas()

        if operation:
            if operation not in schemas:
                return {
                    "ok": False,
                    "error": {
                        "code": "UNKNOWN_OPERATION",
                        "layer": "interfaces.mcp",
                        "message": f"{operation!r} is not a supported operation.",
                        "details": {"supported": list(SUPPORTED_OPERATIONS)},
                    },
                }
            return {"ok": True, "operation": operation, "schema": schemas[operation]}

        return {
            "ok": True,
            "tool_schema_version": VERSIONS["tool_schema"],
            "plan_schema_version": VERSIONS["plan_schema"],
            "operations": [_summarise(name, schemas[name]) for name in SUPPORTED_OPERATIONS],
            "not_implemented": NOT_IMPLEMENTED,
            "how_to_choose": {
                "a_section_is_hatched_over_holes_or_bosses": (
                    "add_hatch takes island_operations: the ids of the operations "
                    "whose outlines are voids in the fill. Use it for anything the "
                    "engine places, such as an array of bolt holes, whose positions "
                    "are computed during expansion and are not in your plan. A hatch "
                    "laid over an undeclared void claims material that is not there "
                    "and fails verification."
                ),
                "the_output_is_a_table_or_schedule": (
                    "Use draw_table_from_data. One operation draws the whole table: "
                    "Python computes every border, heading and cell position and "
                    "copies each value from the dataset. A schedule has no "
                    "coordinates, so add_texts_from_data cannot be used for it."
                ),
                "repeated_lines_come_from_data": (
                    "Use draw_lines_from_data when a line per record is wanted: grid "
                    "axes, level lines, setting-out lines. Both endpoints are read from "
                    "the record, so a nine-line grid is ONE operation. Derive the "
                    "endpoint fields with transform_normalized_data (distinct, then "
                    "calculate or grid) rather than hand-writing a draw_line each."
                ),
                "geometry_is_in_an_input_file": (
                    "Use a *_from_data operation: "
                    f"{', '.join(sorted(DATA_DRIVEN_OPERATIONS))}. One operation draws every "
                    "row, so 200 columns is ONE operation. Never emit one explicit operation "
                    "per row, and never call calculate_* once per row -- the engine does that "
                    "expansion itself using the client's own values."
                ),
                "geometry_was_described_in_words": (
                    "Compose explicit operations (draw_rectangle, draw_circle, ...) and use "
                    "the calculate_* tools for the arithmetic."
                ),
                "the_same_component_repeats_at_a_spacing": (
                    "Use array_pattern. Give the shape once and the rule -- "
                    "rectangular rows and columns, a polar sweep, or a count "
                    "along a path -- and Python computes every placement. A bar "
                    "set, a bolt circle, a row of piles and stiffeners along a "
                    "web are all one operation each. Never write one operation "
                    "per repeat: the spacing then lives in the coordinates and "
                    "cannot be checked against what was asked for."
                ),
                "a_region_must_be_filled_or_sectioned": (
                    "Use add_hatch with the closed boundary, and list any "
                    "openings as islands so they are subtracted. Pattern SOLID "
                    "gives a solid fill. Python computes the area the fill "
                    "should have and verification compares it with the area "
                    "AutoCAD reports, so the boundary has to actually close."
                ),
                "a_symbol_repeats_with_different_labels": (
                    "Define it once with define_block, then place it with "
                    "insert_block, or with insert_blocks_from_data to place one "
                    "per source record and fill its attributes from named "
                    "fields. Grid bubbles, member marks, level markers and "
                    "section flags are blocks with attributes, not loose text "
                    "and circles."
                ),
                "a_circular_feature_needs_its_size_dimensioned": (
                    "Use add_radial_dimension with kind radius or diameter. It "
                    "takes the centre, the radius and the angle the leader "
                    "attaches at; Python computes the chord points exactly. Use "
                    "add_angular_dimension for an included angle between two "
                    "legs and add_ordinate_dimension for a position from the "
                    "drawing origin."
                ),
                "a_note_runs_to_several_lines": (
                    "Use add_mtext and put real newlines in the text; they "
                    "become paragraph breaks. Set width to wrap. Use add_text "
                    "only for single-line labels, where justification matters."
                ),
                "a_shape_is_an_ellipse_or_a_regular_polygon": (
                    "Use draw_ellipse (major and minor axis lengths plus a "
                    "rotation) or draw_polygon (sides and radius, inscribed for "
                    "a vertex radius and not inscribed for an across-flats "
                    "size). Do not approximate either with a polyline."
                ),
            },
            "capability_invariants": {
                "what_they_are": (
                    "Properties the engine proves about a drawing by checking the "
                    "drawn values against the source file: no count and no table "
                    "rule can express them. State such a requirement on its own "
                    "with table and coverage null. Naming it in `invariant` is "
                    "optional and no operation needs it in satisfies -- Python "
                    "derives the association from the operations in the plan."
                ),
                "invariants": {
                    name: {"proves": spec["description"],
                           "established_by": spec["providers"]}
                    for name, spec in INVARIANTS.items()
                },
            },
            "rules": [
                "Every layer used must first be created by a create_layer operation.",
                "Leave a table column width and row height null unless the user "
                "asked for those values; Python measures the text and sizes them.",
                "Do not sort, group or filter a dataset unless the user asked: "
                "records are drawn in the order the source file lists them.",
                "Operation ids must be unique; depends_on may only reference earlier ids.",
                "Coordinates are in the plan's units, X to the right and Y upwards.",
                "Set requires_clarification instead of inventing a value you were not given.",
            ],
        }

    @mcp.tool()
    def get_drawing_standards() -> dict[str, Any]:
        """The CAD standards in force: units, text-height limits, suggested
        layer names and colours, and hard coordinate limits.

        Suggested layer names are guidance, not a closed list.
        """
        settings = Settings.load()
        return {"ok": True, "standards": settings.standards()}

    @mcp.tool()
    def validate_drawing_plan(job_id: str, plan: dict) -> dict[str, Any]:
        """Check a draft plan without drawing anything.

        Runs the same validation the engine runs before execution: operation
        schemas, dependencies, layer declarations, dataset fields, coordinate
        ranges and drawing standards. Returns the issues so you can fix them.

        Args:
            job_id: The current job id.
            plan: A draft plan object, same shape as submit_drawing_plan takes.
        """
        settings = Settings.load()
        try:
            # The same reader submit_drawing_plan uses, so a plan that passes
            # this self-check is a plan that can be submitted.
            draft = PlanDraft.from_tool_arguments(plan)
        except ValidationError as exc:
            return {
                "ok": False,
                "passed": False,
                "errors": [{"path": ".".join(map(str, error["loc"])),
                            "code": error["type"], "message": error["msg"]}
                           for error in exc.errors(include_url=False, include_input=False)[:25]],
                "hint": "Fix the operation objects against get_supported_operations schemas.",
            }

        candidate = DrawingPlan(
            job_id=job_id,
            drawing_name=draft.drawing_name,
            units=draft.units,
            source_files=draft.source_files,
            datasets=draft.datasets,
            requirements=draft.requirements,
            operations=draft.operations,
            missing_information=draft.missing_information,
            assumptions=draft.assumptions,
            requires_clarification=draft.requires_clarification,
            clarification_questions=draft.clarification_questions,
            planner=PlannerInfo(
                prompt_version=VERSIONS["prompt"], tool_schema_version=VERSIONS["tool_schema"]
            ),
            output=PlanOutput(dwg_name="preview.dwg"),
        )

        store = DatasetStore(settings.outputs_dir)
        datasets = {}
        for name in set(draft.datasets) | set(store.names(job_id)):
            try:
                datasets[name] = store.load(job_id, name)
            except Exception:
                continue

        report = validate_plan(candidate, datasets, settings.standards())

        entities = None
        requirements = None
        if report.passed:
            # Expansion is the real test: it reads every referenced value out of
            # the datasets, so it catches problems schema checks cannot see.
            try:
                program = expand_plan(candidate, datasets, settings.standards())
                entities = program.expected_entities
                requirements = verify_requirements(candidate, program, datasets, settings.standards())
            except Exception as exc:
                return {
                    "ok": True,
                    "passed": False,
                    "issues": [i.model_dump() for i in report.issues],
                    "expansion_error": str(exc),
                    "hint": "A data-driven operation referenced a missing or non-numeric value.",
                }

        return {
            "ok": True,
            "passed": report.passed,
            "entities_that_would_be_created": entities,
            "issues": [i.model_dump() for i in report.issues[:40]],
            "requirements_passed": requirements.passed if requirements else None,
            "requirements_feedback": requirements.as_feedback()[:4000] if requirements else "",
        }
