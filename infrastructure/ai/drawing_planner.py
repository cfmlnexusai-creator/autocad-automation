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

from typing import Any

from application.services.dataset_service import DatasetStore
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
from interfaces.mcp.tools import PLANNING_SAFE_TOOLS

log = get_logger("ai.planner")

SUBMIT_TOOL = "submit_drawing_plan"


def submit_tool_definition() -> dict[str, Any]:
    """The terminal tool. Its schema is the plan contract itself."""
    draft_schema = PlanDraft.model_json_schema()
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
            "parameters": _openai_schema(draft_schema),
        },
    }


#: Schema keywords that cost tokens on every single turn without changing what
#: the model is allowed to send. Field names, types and enums carry the meaning;
#: prose belongs in get_supported_operations, which is fetched once.
_STRIPPED_KEYWORDS = {"title", "description", "default", "examples"}


def _openai_schema(schema: dict, compact: bool = True) -> dict:
    """Convert a Pydantic schema into the form OpenAI accepts, as small as possible.

    Pydantic emits ``oneOf`` for discriminated unions where OpenAI wants
    ``anyOf``. Beyond that, this strips documentation keywords: the full
    submit schema is resent with every request in a planning session, so a
    13 KB schema over twenty turns is 65k tokens of repeated prose.
    """

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for key, value in node.items():
                if key == "oneOf":
                    out["anyOf"] = [walk(v) for v in value]
                elif key == "discriminator":
                    continue
                elif compact and key in _STRIPPED_KEYWORDS:
                    continue
                else:
                    out[key] = walk(value)
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


class DrawingPlanner:
    """Implements domain.contracts.DrawingPlanner."""

    mode = "openai"

    def __init__(self, settings: Settings, client: OpenAIClient, mcp: McpStdioClient) -> None:
        self.settings = settings
        self.client = client
        self.mcp = mcp
        self.model = client.model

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
        files_block = "\n".join(f"- {f}" for f in input_files) or "- (none provided)"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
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
            allowed_tools=PLANNING_SAFE_TOOLS,
            max_tool_calls=self.settings.max_tool_calls,
        )

        accepted: PlanDraft | None = None
        rounds = 0

        def on_submit(arguments: dict) -> tuple[bool, Any]:
            """Validate the submission; reject it back to the model if it is wrong."""
            nonlocal accepted
            try:
                draft = PlanDraft.model_validate(arguments)
            except Exception as exc:
                log.warning("rejected submission: schema invalid")
                return False, {
                    "accepted": False,
                    "reason": "schema_invalid",
                    "errors": str(exc)[:3000],
                    "hint": "Check get_supported_operations for the exact operation schemas.",
                }

            problems = self._pre_checks(draft, job_id)
            if problems:
                log.warning("rejected submission: %d pre-check problem(s)", len(problems))
                return False, {
                    "accepted": False,
                    "reason": "validation_failed",
                    "errors": problems,
                }

            accepted = draft
            return True, draft

        reason, payload, _ = orchestrator.run(
            messages,
            terminal_tools={SUBMIT_TOOL: on_submit},
            extra_tool_defs=[submit_tool_definition()],
        )
        rounds += 1

        if reason == "no_tool_call" and isinstance(payload, str) and payload.strip():
            # The model answered in prose instead of submitting. Almost always
            # it is asking for something it refuses to invent, which is the
            # right instinct expressed the wrong way -- turn it into a proper
            # clarification rather than failing the job.
            log.warning("planner replied in prose; treating it as a clarification request")
            accepted = PlanDraft(
                drawing_name="(clarification required)",
                requires_clarification=True,
                missing_information=["The planner did not submit a plan; see its question."],
                clarification_questions=[payload.strip()[:1500]],
            )
        elif reason != "submitted" or accepted is None:
            raise AIPlanningError(
                "The planner finished without submitting a drawing plan.",
                details={
                    "reason": reason,
                    "last_message": str(payload)[:1000],
                    "tools_called": [e["tool"] for e in orchestrator.trace.entries],
                },
            )

        stats = {
            "planning_duration_s": round(_time.perf_counter() - started_at, 2),
            "prompt_version": PROMPT_VERSION,
            "tool_schema_version": VERSIONS["tool_schema"],
            "model": self.model,
            "tool_calls": len(orchestrator.trace.entries),
            "planning_rounds": rounds,
            "prompt_tokens": self.client.usage.prompt_tokens,
            "completion_tokens": self.client.usage.completion_tokens,
            "cached_tokens": self.client.usage.cached_tokens,
            "api_calls": self.client.usage.calls,
            "estimated_cost_usd": self.settings.price_for(
                self.model,
                self.client.usage.prompt_tokens,
                self.client.usage.completion_tokens,
                self.client.usage.cached_tokens,
            ),
            "trace": orchestrator.trace.as_list(),
        }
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
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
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
            {"role": "user", "content": VALIDATION_FEEDBACK_TEMPLATE.format(issues=issues)},
        ]

        orchestrator = ToolOrchestrator(
            client=self.client,
            mcp=self.mcp,
            allowed_tools=PLANNING_SAFE_TOOLS,
            max_tool_calls=max(6, self.settings.max_tool_calls // 2),
        )
        accepted: PlanDraft | None = None

        def on_submit(arguments: dict) -> tuple[bool, Any]:
            nonlocal accepted
            try:
                candidate = PlanDraft.model_validate(arguments)
            except Exception as exc:
                return False, {
                    "accepted": False, "reason": "schema_invalid", "errors": str(exc)[:3000]
                }
            problems = self._pre_checks(candidate, job_id)
            if problems:
                return False, {
                    "accepted": False, "reason": "validation_failed", "errors": problems
                }
            if previous.operations and len(candidate.operations) < len(previous.operations):
                # A correction that drops work is not a correction.
                return False, {
                    "accepted": False,
                    "reason": "regression",
                    "errors": [
                        f"the revised plan has {len(candidate.operations)} operations, fewer "
                        f"than the {len(previous.operations)} it is correcting. Keep every "
                        "operation that already worked and ADD what is missing."
                    ],
                }
            accepted = candidate
            return True, accepted

        reason, payload, _ = orchestrator.run(
            messages,
            terminal_tools={SUBMIT_TOOL: on_submit},
            extra_tool_defs=[submit_tool_definition()],
        )
        if reason != "submitted" or accepted is None:
            raise AIPlanningError(
                "The planner did not submit a corrected plan.",
                details={"reason": reason, "last_message": str(payload)[:1000]},
            )

        return accepted, {
            "planning_duration_s": round(_time.perf_counter() - started_at, 2),
            "tool_calls": len(orchestrator.trace.entries),
            "trace": orchestrator.trace.as_list(),
            "prompt_tokens": self.client.usage.prompt_tokens,
            "completion_tokens": self.client.usage.completion_tokens,
            "cached_tokens": self.client.usage.cached_tokens,
            "api_calls": self.client.usage.calls,
            "estimated_cost_usd": self.settings.price_for(
                self.model,
                self.client.usage.prompt_tokens,
                self.client.usage.completion_tokens,
                self.client.usage.cached_tokens,
            ),
        }

    # -- cheap checks done before the expensive ones ----------------------- #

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
                "radius_field", "diameter_field", "text_field",
            ):
                value = getattr(op, attr, None)
                if value:
                    referenced.append((attr, value))
            for index, column in enumerate(getattr(op, "columns", []) or []):
                referenced.append((f"columns[{index}].field", column.field))

            for attr, value in referenced:
                if value not in fields:
                    problems.append(
                        f"{op.id}: {attr}={value!r} is not a field of dataset "
                        f"{dataset_name!r}. Available fields: {sorted(fields)}. "
                        "Do not invent coordinate fields; a schedule has no "
                        "coordinates, so use draw_table_from_data, which computes "
                        "every position itself."
                    )
        return problems

    def _pre_checks(self, draft: PlanDraft, job_id: str | None = None) -> list[str]:
        problems: list[str] = []
        supported = set(operation_schemas())

        if draft.requires_clarification:
            if not draft.clarification_questions:
                problems.append("requires_clarification is true but no questions were given")
            return problems

        if not draft.operations:
            problems.append("the plan has no operations and does not ask for clarification")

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
        for op in draft.operations:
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
                    expand_plan(candidate, datasets)
            except (DatasetError, PlanExpansionError) as exc:
                problems.append(f"{exc.code}: {exc.message}")

        return problems[:25]
