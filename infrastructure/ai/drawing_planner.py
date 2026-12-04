"""The AI drawing planner.

Given a prompt and input files, the model inspects the files through MCP,
normalises the data, discovers the CAD vocabulary, does its arithmetic with the
geometry tools, and submits a structured plan. There is no rule-based
alternative: planning a new drawing requires the AI.

What the model submits is validated twice -- once against the Pydantic
contract, once against the deterministic plan validator -- and a failure is fed
back as a revision request rather than being accepted or silently patched.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from domain.models.program import EXPECTED_ENTITY_TYPE

from application.services.dataset_service import DatasetStore
from application.services.drafting_skills import skill_context
from application.services.pile_cap_input import DATASET
from config.settings import VERSIONS, Settings
from domain.exceptions import AIPlanningError, DatasetError, PlanExpansionError
from domain.models import (
    DrawingPlan,
    PlanDraft,
    PlannerInfo,
    PlanOutput,
    operation_schemas,
)
from domain.operations import expand_plan
from domain.validators import validate_plan
from infrastructure.ai.openai_client import OpenAIClient
from infrastructure.ai.prompts import (
    CLARIFICATION_TEMPLATE,
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    USER_TEMPLATE,
    VALIDATION_FEEDBACK_TEMPLATE,
)
from infrastructure.ai.tool_orchestrator import ToolOrchestrator
from infrastructure.logging.setup import get_logger
from infrastructure.mcp.client import McpStdioClient
from domain.models.operations import PRIMITIVE_KINDS_BY_OPERATION
from domain.validators.requirements import resolve_invariants
from interfaces.mcp.tools import PLANNING_SAFE_TOOLS

log = get_logger("ai.planner")


def _system_prompt(prompt: str) -> str:
    context, _ = skill_context(prompt)
    return f"{SYSTEM_PROMPT}\n\n{context}" if context else SYSTEM_PROMPT

SUBMIT_TOOL = "submit_drawing_plan"


def submit_tool_definition(*, pile_cap_only: bool = False) -> dict[str, Any]:
    """The terminal tool. Its schema is the plan contract itself."""
    draft_schema = PlanDraft.model_json_schema()
    if pile_cap_only:
        draft_schema["properties"]["operations"]["items"] = {
            "$ref": "#/$defs/DrawPileCapDetail"
        }
        req = draft_schema["$defs"]["Requirement"]["properties"]
        req["coverage"] = {"$ref":"#/$defs/CoverageSpec"}
        req["mandatory"] = {"type":"boolean","enum":[True]}
        coverage = draft_schema["$defs"]["CoverageSpec"]["properties"]
        coverage.update(mode={"type":"string","enum":["at_least_one"]},
                        dataset={"type":"string","enum":[DATASET]}, entity_kinds={"type":"null"})
        definitions = draft_schema.pop("$defs")
        used = {}
        pending = [draft_schema]
        while pending:
            node = pending.pop()
            if isinstance(node, list):
                pending.extend(node)
            elif isinstance(node, dict):
                if reference := node.get("$ref"):
                    name = reference.rsplit("/", 1)[-1]
                    if name not in used:
                        used[name] = definitions[name]
                        pending.append(used[name])
                pending.extend(node.values())
        draft_schema["$defs"] = used
    return {
        "type": "function",
        "function": {
            "name": SUBMIT_TOOL,
            "description": (
                "Submit the finished drawing plan. Call this exactly once, when the "
                "plan is complete and you have validated it. If essential information "
                "is missing, submit with requires_clarification=true and your questions "
                "in clarification_questions instead of inventing values."
            ),
            "strict": True,
            "parameters": _openai_schema(draft_schema),
        },
    }


#: Schema keywords that cost tokens on every single turn without changing what
#: the model is allowed to send. Field names, types and enums carry the meaning;
#: prose belongs in get_supported_operations, which is fetched once.
_SCHEMA_METADATA = {"title", "description", "default", "examples", "discriminator"}


def _openai_schema(schema: dict) -> dict:
    """Adapt Pydantic's schema to strict function calling; Python checks all constraints."""
    result = {key: value for key, value in schema.items() if key not in _SCHEMA_METADATA}
    for key in ("$defs", "properties"):
        if key in result:
            result[key] = {name: _openai_schema(child) for name, child in result[key].items()}
    if "oneOf" in result:
        result["anyOf"] = result.pop("oneOf")
    if "anyOf" in result:
        result["anyOf"] = [_openai_schema(child) for child in result["anyOf"]]
    if "const" in result:
        result["enum"] = [result.pop("const")]
    if "prefixItems" in result:
        items = result.pop("prefixItems")
        if not all(item == items[0] for item in items):
            raise ValueError("Strict tool schemas require homogeneous coordinate tuples")
        result["items"] = items[0]
    if "items" in result:
        result["items"] = _openai_schema(result["items"])
    if result.get("type") == "object":
        properties = result.get("properties", {})
        required = set(result.get("required", []))
        for key, child in properties.items():
            if key not in required and not any(
                option.get("type") == "null" for option in child.get("anyOf", [])
            ):
                properties[key] = {"anyOf": [child, {"type": "null"}]}
        result["required"] = list(properties)
        result["additionalProperties"] = False
    return result


def _parse_draft(arguments: dict) -> PlanDraft:
    """Apply optional defaults without removing unknown or required properties."""
    return PlanDraft.from_tool_arguments(arguments)


def _schema_feedback(exc: ValidationError) -> dict:
    return {
        "accepted": False, "reason": "schema_invalid",
        "errors": [
            {"path": ".".join(str(part) for part in error["loc"]),
             "code": error["type"], "message": error["msg"]}
            for error in exc.errors(include_url=False, include_input=False)[:25]
        ],
        "hint": "Summarize each requirement within 300 characters. Use a table object with dataset and ordered fields for table requirements. "
                "Use null for unused structured-tool options.",
    }


class DrawingPlanner:
    """Implements domain.contracts.DrawingPlanner."""

    mode = "openai"

    def __init__(self, settings: Settings, client: OpenAIClient, mcp: McpStdioClient) -> None:
        self.settings = settings
        self.client = client
        self.mcp = mcp
        self.model = client.model
        self.last_attempt_stats: dict = {}

    def _run_tools(self, orchestrator, messages, started_at, **kwargs):
        import time

        try:
            return orchestrator.run(messages, **kwargs)
        finally:
            usage = self.client.usage
            self.last_attempt_stats = {
                "model": self.model,
                "prompt_version": PROMPT_VERSION,
                "tool_schema_version": VERSIONS["tool_schema"],
                "planning_rounds": 1,
                "planning_duration_s": round(time.perf_counter() - started_at, 2),
                "tool_calls": len(orchestrator.trace.entries),
                "trace": orchestrator.trace.as_list(),
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "cached_tokens": usage.cached_tokens,
                "api_calls": usage.calls,
                "estimated_cost_usd": self.settings.price_for(
                    self.model, usage.prompt_tokens, usage.completion_tokens, usage.cached_tokens
                ),
            }

    def plan(
        self,
        job_id: str,
        prompt: str,
        input_files: list[str],
        clarifications: list[tuple[str, str]] | None = None,
    ) -> tuple[PlanDraft, dict[str, Any]]:
        """Return the accepted draft plus planning statistics and the tool trace."""
        import time as _time

        started_at = _time.perf_counter()
        prepared_detail = DATASET in self._dataset_fields(job_id)
        system = _system_prompt(prompt + (" pile cap" if prepared_detail else ""))
        if prepared_detail:
            system += "\nThe validated input identifies a pile cap detail. Call find_drafting_skills with intent 'pile cap' before inspecting the dataset."
        files_block = "\n".join(f"- {f}" for f in input_files) or "- (none provided)"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": USER_TEMPLATE.format(
                    job_id=job_id, files=files_block, prompt=prompt.strip()
                ),
            },
        ]
        if clarifications:
            answers = "\n".join(f"Q: {q}\nA: {a}" for q, a in clarifications)
            messages.append(
                {"role": "user", "content": CLARIFICATION_TEMPLATE.format(answers=answers)}
            )

        orchestrator = ToolOrchestrator(
            client=self.client,
            mcp=self.mcp,
            allowed_tools=self._planning_tools(job_id, prompt),
            max_tool_calls=self.settings.max_tool_calls,
        )

        accepted: PlanDraft | None = None

        def on_submit(arguments: dict) -> tuple[bool, Any]:
            """Validate the submission; reject it back to the model if it is wrong."""
            nonlocal accepted
            try:
                draft = _parse_draft(arguments)
            except ValidationError as exc:
                feedback = _schema_feedback(exc)
                log.warning("rejected submission: %s", feedback["errors"])
                return False, feedback

            problems = self._pre_checks(draft, job_id, prompt)
            if prepared_detail and not draft.requires_clarification:
                prior_calls = orchestrator.trace.entries
                if not any(entry["tool"] == "find_drafting_skills" and any(
                    skill.get("id") == "pile-cap-detailing"
                    for skill in (entry["result_preview"] or {}).get("skills", [])
                ) for entry in prior_calls):
                    problems.append("Discover the pile-cap-detailing skill with find_drafting_skills.")
                if not any(entry["tool"] == "inspect_pile_cap_detail"
                           and (entry["result_preview"] or {}).get("ok")
                           for entry in prior_calls):
                    problems.append("Call inspect_pile_cap_detail for the current job before submitting.")
            if problems:
                log.warning("rejected submission: %d pre-check problem(s)", len(problems))
                return False, {
                    "accepted": False,
                    "reason": "validation_failed",
                    "errors": problems,
                }

            accepted = draft
            return True, draft

        reason, payload, _ = self._run_tools(
            orchestrator, messages, started_at,
            terminal_tools={SUBMIT_TOOL: on_submit},
            extra_tool_defs=[submit_tool_definition(pile_cap_only=prepared_detail)],
            initial_tools=frozenset({"find_drafting_skills"}) if prepared_detail else
            frozenset({"inspect_sheet", "inspect_workbook", "read_sheet_range"})
            if input_files else None,
        )

        if reason != "submitted" or accepted is None:
            raise AIPlanningError(
                "The planner finished without submitting a drawing plan.",
                details={
                    "reason": reason,
                    "last_message": str(payload)[:1000],
                    "tools_called": [e["tool"] for e in orchestrator.trace.entries],
                },
            )

        stats = self.last_attempt_stats.copy()
        log.info(
            "plan accepted: %d operations after %d tool call(s)",
            len(accepted.operations), stats["tool_calls"],
        )
        return accepted, stats

    def revise(
        self,
        job_id: str,
        prompt: str,
        input_files: list[str],
        previous: PlanDraft,
        issues: str,
    ) -> tuple[PlanDraft, dict[str, Any]]:
        """Ask for a corrected plan after deterministic validation rejected one."""
        import time as _time

        started_at = _time.perf_counter()
        files_block = "\n".join(f"- {f}" for f in input_files) or "- (none provided)"
        store = DatasetStore(self.settings.outputs_dir)
        saved_datasets = {}
        for name, fields in self._dataset_fields(job_id).items():
            dataset = store.load(job_id, name)
            saved_datasets[name] = {"fields": fields, "records": len(dataset.records)}
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _system_prompt(prompt)},
            {
                "role": "user",
                "content": USER_TEMPLATE.format(
                    job_id=job_id, files=files_block, prompt=prompt.strip()
                ),
            },
            {
                "role": "assistant",
                "content": "Previously submitted plan:\n" + previous.model_dump_json(),
            },
            {"role": "user", "content": (
                "Datasets already available for this job (including unused derived inputs):\n"
                + json.dumps(saved_datasets, separators=(",", ":"))
                + "\nReuse these in drawing operations.\n"
                + VALIDATION_FEEDBACK_TEMPLATE.format(issues=issues)
            )},
        ]

        orchestrator = ToolOrchestrator(
            client=self.client,
            mcp=self.mcp,
            allowed_tools=self._planning_tools(job_id, prompt)
            - {"get_normalized_data", "transform_normalized_data"},
            max_tool_calls=max(6, self.settings.max_tool_calls // 2),
        )
        accepted: PlanDraft | None = None

        def on_submit(arguments: dict) -> tuple[bool, Any]:
            nonlocal accepted
            try:
                candidate = _parse_draft(arguments)
            except ValidationError as exc:
                return False, _schema_feedback(exc)
            problems = self._pre_checks(candidate, job_id, prompt)
            if problems:
                return False, {
                    "accepted": False, "reason": "validation_failed", "errors": problems
                }
            if candidate.requirements != previous.requirements:
                return False, {"accepted": False, "reason": "requirement_contract_changed",
                               "errors": ["Preserve the original requirements exactly."]}
            accepted = candidate
            return True, accepted

        reason, payload, _ = self._run_tools(
            orchestrator, messages, started_at,
            terminal_tools={SUBMIT_TOOL: on_submit},
            extra_tool_defs=[submit_tool_definition()],
        )
        if reason != "submitted" or accepted is None:
            raise AIPlanningError(
                "The planner did not submit a corrected plan.",
                details={"reason": reason, "last_message": str(payload)[:1000]},
            )

        return accepted, self.last_attempt_stats.copy()

    def _planning_tools(self, job_id: str, prompt: str) -> frozenset[str]:
        if DATASET in self._dataset_fields(job_id):
            return frozenset({"find_drafting_skills", "inspect_pile_cap_detail"})
        allowed = PLANNING_SAFE_TOOLS
        allowed -= {"inspect_pile_cap_detail"}
        skills = {row["id"] for row in skill_context(prompt)[1]}
        if not skills:
            allowed -= {"find_drafting_skills"}
        if "pile-cap-detailing" not in skills:
            allowed -= {"check_pile_cap_parameters"}
        if not (self.settings.job_dir(job_id) / "reference_index.json").is_file():
            allowed -= {"query_reference_region"}
        return allowed

    def _dataset_fields(self, job_id: str) -> dict[str, list[str]]:
        """The fields each normalised dataset actually has, for this job."""
        store = DatasetStore(self.settings.outputs_dir)
        available: dict[str, list[str]] = {}
        for name in store.names(job_id):
            try:
                available[name] = store.load(job_id, name).field_names
            except Exception:  # a dataset that will not load is reported elsewhere
                continue
        return available

    def _check_field_references(
        self, draft: PlanDraft, available: dict[str, list[str]]
    ) -> list[str]:
        """Reject references to datasets and fields that do not exist.

        Checked here rather than after submission so the model is corrected
        while the conversation is still cheap, and told what it may use instead
        of being left to guess again.
        """
        problems: list[str] = []
        for op in draft.operations:
            dataset_name = getattr(op, "dataset", None)
            if not dataset_name:
                continue
            if dataset_name not in available:
                problems.append(
                    f"{op.id}: dataset {dataset_name!r} does not exist. "
                    f"Datasets created so far: {sorted(available) or 'none'}. "
                    "Create it with get_normalized_data before referring to it."
                )
                continue

            fields = available[dataset_name]
            referenced: list[tuple[str, str]] = []
            for attr in (
                "x_field", "y_field", "width_field", "height_field",
                "x1_field", "y1_field", "x2_field", "y2_field",
                "radius_field", "diameter_field", "text_field",
            ):
                value = getattr(op, attr, None)
                if value:
                    referenced.append((attr, value))
            for index, column in enumerate(getattr(op, "columns", []) or []):
                referenced.append((f"columns[{index}].field", column.field))

            for attr, value in referenced:
                if value not in fields:
                    message = (f"{op.id}: {attr}={value!r} is not a field of dataset "
                               f"{dataset_name!r}. Available fields: {sorted(fields)}.")
                    if op.type == "draw_lines_from_data":
                        message += (" For a fixed line ordinate, use its numeric coordinate "
                                    "option and leave its field option unset.")
                    problems.append(message)
        return problems

    def _pre_checks(
        self, draft: PlanDraft, job_id: str | None = None, user_prompt: str = ""
    ) -> list[str]:
        problems: list[str] = []
        supported = set(operation_schemas())

        if draft.requires_clarification:
            if not draft.clarification_questions:
                problems.append("requires_clarification is true but no questions were given")
            return problems

        if not draft.operations:
            problems.append("the plan has no operations and does not ask for clarification")

        if job_id and DATASET in self._dataset_fields(job_id):
            if (draft.units != "mm" or len(draft.operations) != 1
                    or draft.operations[0].type != "draw_pile_cap_detail"
                    or draft.operations[0].dataset != DATASET):
                problems.append("Use one draw_pile_cap_detail operation on pile_cap_detail in mm. "
                                "The source already defines the complete geometry and annotation.")
            if (len(draft.requirements) != 1 or not draft.requirements[0].coverage
                    or draft.requirements[0].coverage.dataset != DATASET
                    or draft.requirements[0].coverage.mode != "at_least_one"
                    or draft.requirements[0].coverage.entity_kinds
                    or not draft.requirements[0].mandatory):
                problems.append("Use one mandatory requirement with at_least_one coverage "
                                "for the complete pile_cap_detail operation; leave entity_kinds "
                                "unset so every authored object is verified.")

        wording = user_prompt.casefold()
        dimensions = [op for op in draft.operations if op.type == "add_dimension"]
        two_axes = (
            "overall dimensions" in wording and "horizontal" not in wording
            and "vertical" not in wording
        ) or all(word in wording for word in ("horizontal", "vertical", "dimensions"))
        if two_axes:
            axes = {
                "horizontal" if op.start[1] == op.end[1] else "vertical"
                for op in dimensions
                if (op.start[0] == op.end[0]) != (op.start[1] == op.end[1])
            }
            missing = {"horizontal", "vertical"} - axes
            if missing:
                problems.append(
                    f"Overall dimensions must cover both directions. Add the missing "
                    f"{' and '.join(sorted(missing))} add_dimension operation(s) "
                    "using the source extents and the requested offset."
                )
        for op in dimensions:
            if "offset" not in wording:
                continue
            if (op.kind == "linear_horizontal" and op.dim_line[1] == op.start[1]) or (
                op.kind == "linear_vertical" and op.dim_line[0] == op.start[0]
            ):
                problems.append(
                    f"{op.id}: dim_line is on the measured edge. Offset Y for a "
                    "horizontal dimension and X for a vertical dimension."
                )

        # Requirements are not optional. Without them nothing can be checked for
        # completeness, and an incomplete drawing would pass unnoticed -- which
        # is exactly the failure this contract exists to prevent.
        requirement_ids = {r.id for r in draft.requirements}
        if draft.operations and not draft.requirements:
            problems.append(
                "`requirements` is empty. Break the user's request into atomic "
                "requirements R1, R2, ... and give each a coverage rule where it is "
                "countable. Every drawing operation must then list the requirement "
                "ids it serves in `satisfies`."
            )
        requirements = {r.id: r for r in draft.requirements}
        if len(requirements) != len(draft.requirements):
            problems.append("Requirement IDs must be unique.")
        table_claims = {
            claimed
            for op in draft.operations if op.type == "draw_table_from_data"
            for claimed in op.satisfies
        }
        for requirement in draft.requirements:
            if (requirement.mandatory and requirement.table is None
                    and requirement.coverage is None and not resolve_invariants(requirement)
                    and not any(requirement.id in op.satisfies and op.type != "create_layer"
                                for op in draft.operations)):
                hint = (
                    " If this describes the same table, include its requested values in "
                    "the existing table rule and consolidate the requirement there."
                    if table_claims else ""
                )
                problems.append(
                    f"{requirement.id}: no drawing operation claims this mandatory "
                    f"requirement, {requirement.text!r}. Link it to the operation that "
                    f"draws it or supply the correct typed rule.{hint}"
                )
            if requirement.table and requirement.coverage:
                problems.append(
                    f"{requirement.id} has a table rule for dataset "
                    f"{requirement.table.dataset!r} and a coverage rule for dataset "
                    f"{requirement.coverage.dataset!r}. A table requirement takes the "
                    "table rule only: set coverage to null. If the two datasets are "
                    "both really required, state them as two requirements."
                )
            # A table rule describes a draw_table_from_data operation. Catching
            # it here costs one message in this session; letting it through
            # costs a full verification pass and a correction round that cannot
            # succeed, which is how these plans used to burn their budget.
            if requirement.table and requirement.id not in table_claims:
                served = sorted({
                    op.type for op in draft.operations if requirement.id in op.satisfies
                } - {"create_layer"})
                problems.append(
                    f"{requirement.id} has a table rule but no draw_table_from_data "
                    f"operation claims it"
                    + (f"; it is served by {served}" if served else "")
                    + ". Use a table rule only for a table. For countable geometry use a "
                      "coverage rule with the dataset and mode; for a property of the "
                      "drawing process state the requirement on its own with both rules null."
                )
            if requirement.coverage:
                invalid = set(requirement.coverage.entity_kinds or ()) - EXPECTED_ENTITY_TYPE.keys()
                if invalid:
                    problems.append(
                        f"{requirement.id}: unsupported primitive filters {sorted(invalid)}. "
                        f"Use the expanded primitive kinds: "
                        f"{sorted(EXPECTED_ENTITY_TYPE)}."
                    )
                # A filter naming a primitive the claiming operations never emit
                # counts nothing and reports "expected 1, found 0", which looks
                # like missing geometry rather than a mis-stated filter. The
                # operations declare what they produce, so say which it is.
                wanted = set(requirement.coverage.entity_kinds or ())
                claiming = [
                    op for op in draft.operations
                    if requirement.id in op.satisfies and op.type != "create_layer"
                ]
                if (requirement.coverage.mode == "every_record" and len(claiming) == 1
                        and claiming[0].type == "draw_polyline"
                        and re.search(r"\b(?:one|single)\b[^.]*\bpolyline\b",
                                      requirement.text, re.IGNORECASE)):
                    problems.append(
                        f"{requirement.id}: the request is for one polyline. Use "
                        "coverage.mode='at_least_one' and retain the source dataset, "
                        "all vertices in order, and the requested closure. "
                        "The vertices are inputs to one entity."
                    )
                # A countable requirement claimed only by setup operations can
                # only ever count zero, and the report then reads as missing
                # geometry instead of a missing association.
                if not claiming:
                    setup = [op.id for op in draft.operations
                             if requirement.id in op.satisfies]
                    problems.append(
                        f"{requirement.id} has a coverage rule but no drawing operation "
                        f"claims it"
                        + (f"; only {setup} claim it, and those create layers rather than "
                           "entities" if setup else "")
                        + ". Add the requirement id to the operation that actually draws "
                          "it, or the count can only be zero."
                    )
                producible = {
                    kind for op in claiming
                    for kind in PRIMITIVE_KINDS_BY_OPERATION.get(op.type, ())
                }
                if wanted and claiming and not (wanted & producible):
                    served = ", ".join(
                        f"{op.id} ({op.type}) produces "
                        f"{sorted(PRIMITIVE_KINDS_BY_OPERATION.get(op.type, ()))}"
                        for op in claiming[:4]
                    )
                    problems.append(
                        f"{requirement.id}: coverage.entity_kinds {sorted(wanted)} names no "
                        f"primitive its claiming operations produce, so it would count zero. "
                        f"{served}. Filter on one of {sorted(producible)}, or claim the "
                        "requirement from the operation that does produce it."
                    )
        for op in draft.operations:
            if op.type == "draw_table_from_data":
                if (op.title and "text height" in wording
                        and not re.search(r"\btitle(?: text)? height\b", wording)
                        and op.title_height != op.text_height):
                    problems.append(
                        f"{op.id}: set title_height to the requested common text height "
                        f"({op.text_height:g}) so the title uses the same size."
                    )
                if re.search(r"\btop[- ]left\s+(?:table\s+)?origin\b", wording):
                    if op.origin_anchor != "top_left":
                        problems.append(f"{op.id}: set origin_anchor='top_left', keeping the supplied coordinates.")
                    for claim in op.satisfies:
                        requirement = requirements.get(claim)
                        if requirement and requirement.table and requirement.table.origin_anchor != "top_left":
                            problems.append(
                                f"{claim}: set table.origin_anchor='top_left' to record the requested corner."
                            )
                for claimed in op.satisfies:
                    requirement = requirements.get(claimed)
                    # A requirement stating a capability invariant has no table
                    # rule by design and is verified against the source file, so
                    # a table operation may name it. Demanding a table rule here
                    # is what made such a requirement unsatisfiable by any plan.
                    if (requirement is not None and requirement.table is None
                            and not resolve_invariants(requirement)):
                        problems.append(f"{op.id} -> {claimed}: a table requires a table rule "
                                        "with dataset and ordered fields; omit coverage.")
            for claimed in op.satisfies:
                if claimed not in requirement_ids:
                    problems.append(
                        f"{op.id}: satisfies {claimed!r}, which is not in `requirements`"
                    )
        unclaimed = [
            op.id for op in draft.operations if op.type != "create_layer" and not op.satisfies
        ]
        if draft.requirements and unclaimed:
            problems.append(
                f"these operations serve no stated requirement: {unclaimed[:10]}. "
                "Either map them to a requirement or remove them."
            )

        declared: set[str] = set()
        seen: set[str] = set()
        for op in draft.operations:
            if op.type not in supported:
                problems.append(f"{op.id}: unsupported operation type {op.type!r}")
            if op.id in seen:
                problems.append(f"duplicate operation id {op.id!r}")
            seen.add(op.id)
            if op.type == "create_layer":
                declared.add(op.name)
            else:
                layer = getattr(op, "layer", None)
                if layer and layer not in declared:
                    problems.append(
                        f"{op.id}: layer {layer!r} is used before any create_layer makes it"
                    )
            dataset = getattr(op, "dataset", None)
            if dataset and dataset not in draft.datasets:
                problems.append(
                    f"{op.id}: dataset {dataset!r} is not listed in the plan's datasets"
                )

        if job_id:
            problems += self._check_field_references(draft, self._dataset_fields(job_id))
        if job_id and not problems:
            store = DatasetStore(self.settings.outputs_dir)
            candidate = DrawingPlan(
                **draft.model_dump(), job_id=job_id,
                planner=PlannerInfo(prompt_version=PROMPT_VERSION,
                                    tool_schema_version=VERSIONS["tool_schema"]),
                output=PlanOutput(dwg_name="preview.dwg"),
            )
            try:
                datasets = store.load_all(job_id, draft.datasets)
                validation = validate_plan(candidate, datasets, self.settings.standards())
                problems.extend(issue.as_feedback_line() for issue in validation.errors)
                if validation.passed:
                    expand_plan(candidate, datasets, self.settings.standards())
            except (DatasetError, PlanExpansionError) as exc:
                problems.append(f"{exc.code}: {exc.message}")

        return problems[:25]
