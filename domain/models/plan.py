"""The drawing plan -- the AI's output and the engine's input.

The plan is the contract between "what the AI decided" and "what AutoCAD will
do". It is saved before execution, hashed, approved against that hash, and
replayable without the AI.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from domain.models.common import PLAN_SCHEMA_VERSION, Units, utc_now
from domain.models.operations import Operation
from domain.models.requirements import Requirement


class DraftingSkillVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PlannerInfo(BaseModel):
    """Which AI produced the plan, and what it cost."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["openai", "replay"] = "openai"
    model: str | None = None
    prompt_version: str
    tool_schema_version: str
    tool_calls: int = 0
    planning_rounds: int = 1
    prompt_tokens: int = 0
    completion_tokens: int = 0
    estimated_cost_usd: float = 0.0
    drafting_skills: list[DraftingSkillVersion] = Field(default_factory=list)


class PlanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dwg_name: str
    template: str | None = None


class DrawingPlan(BaseModel):
    """A complete, executable description of one drawing."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["2.0"] = PLAN_SCHEMA_VERSION
    job_id: str
    drawing_name: str = Field(min_length=1, max_length=120)
    units: Units = "mm"
    coordinate_system: Literal["WCS"] = "WCS"
    drawing_space: Literal["model"] = "model"
    standards_version: str = "1.0"

    source_files: list[str] = Field(default_factory=list)
    datasets: list[str] = Field(
        default_factory=list, description="Normalised dataset names the operations use."
    )

    requirements: list[Requirement] = Field(default_factory=list)
    operations: list[Operation] = Field(default_factory=list)

    missing_information: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    requires_clarification: bool = False
    clarification_questions: list[str] = Field(default_factory=list)

    created_at: datetime = Field(default_factory=utc_now)
    planner: PlannerInfo
    output: PlanOutput
    user_prompt: str = ""

    def canonical_json(self) -> str:
        """Stable serialisation used for hashing and for approval binding."""
        data = self.model_dump(mode="json", exclude={"created_at"})
        if not data["planner"]["drafting_skills"]:
            del data["planner"]["drafting_skills"]
        for requirement in data["requirements"]:
            if requirement["table"] is None:
                del requirement["table"]
            else:
                for key in ("source_record_count", "origin_anchor"):
                    if requirement["table"][key] is None:
                        del requirement["table"][key]
        for operation in data["operations"]:
            if operation["type"] == "draw_lines_from_data":
                for axis in ("x1", "y1", "x2", "y2"):
                    if operation[axis] is None:
                        del operation[axis]
            if operation["type"] == "draw_table_from_data" and operation["origin_anchor"] == "bottom_left":
                del operation["origin_anchor"]
            if operation["type"] == "draw_grid_from_data" and not operation["extension"]:
                del operation["extension"]
            if operation["type"] == "draw_polyline" and operation["bulges"] is None:
                del operation["bulges"]
        return json.dumps(data, sort_keys=True, separators=(",", ":"))

    def plan_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()[:32]


class PlanDraft(BaseModel):
    """What the AI submits. Server-owned fields are added afterwards.

    Keeping this separate stops the model from setting the job id, planner
    statistics or output path, all of which the application owns.
    """

    model_config = ConfigDict(extra="forbid")

    drawing_name: str = Field(min_length=1, max_length=120)
    units: Units = "mm"
    source_files: list[str] = Field(default_factory=list)
    datasets: list[str] = Field(default_factory=list)
    requirements: list[Requirement] = Field(default_factory=list)
    operations: list[Operation] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    requires_clarification: bool = False
    clarification_questions: list[str] = Field(default_factory=list)

    @classmethod
    def from_tool_arguments(cls, arguments: dict) -> "PlanDraft":
        """Validate a plan exactly as the submit tool does.

        Strict function calling requires every property to be present, so the
        model sends ``null`` for options it is not using. Those nulls have to be
        dropped before validation or Pydantic rejects ``depends_on: null`` and
        ``linetype: null`` -- and when only the submit tool did this, the
        planner's own ``validate_drawing_plan`` self-check rejected payloads
        that submission would have accepted, costing a round trip each time it
        tried to check its work.
        """
        schema = cls.model_json_schema()
        definitions = schema.get("$defs", {})

        def unwrap(value, node):
            if "$ref" in node:
                node = definitions[node["$ref"].rsplit("/", 1)[-1]]
            variants = node.get("oneOf") or node.get("anyOf")
            if variants and isinstance(value, dict):
                objects = [definitions[v["$ref"].rsplit("/", 1)[-1]]
                           for v in variants if "$ref" in v]
                if len(objects) == 1:
                    return unwrap(value, objects[0])
                for obj in objects:
                    if obj.get("properties", {}).get("type", {}).get("const") == value.get("type"):
                        return unwrap(value, obj)
            if isinstance(value, dict) and "properties" in node:
                properties = node["properties"]
                required = node.get("required", [])
                return {key: unwrap(item, properties.get(key, {}))
                        for key, item in value.items()
                        if item is not None or key in required or key not in properties}
            if isinstance(value, list) and "items" in node:
                return [unwrap(item, node["items"]) for item in value]
            return value

        return cls.model_validate(unwrap(arguments, schema))

class Approval(BaseModel):
    """A trusted, application-written authorisation for one exact plan.

    Written only by the approval path in the application layer. Execution reads
    it; nothing that asks to draw may create it.
    """

    model_config = ConfigDict(extra="forbid")

    job_id: str
    plan_hash: str
    #: Hash of the normalised datasets the plan reads. Editing a dataset after
    #: approval changes the geometry a *_from_data operation produces while the
    #: plan hash stays identical, so the approval has to cover it.
    dataset_hash: str | None = None
    #: Hash of the expanded execution program -- the actual primitives.
    program_hash: str | None = None
    standards_hash: str | None = None
    #: Drawing standards version in force when the plan was approved.
    standards_version: str | None = None
    approved: bool
    #: The validation result the approver was shown. An approval granted over a
    #: failing plan is not usable.
    validation_passed: bool
    validation_hash: str | None = None
    requirements_passed: bool | None = None
    approved_at: datetime = Field(default_factory=utc_now)
    source: ApprovalSource = "cli_interactive"
    approved_by: str | None = None
    note: str | None = None


#: Who may authorise a drawing. There is deliberately no "api" source: a caller
#: cannot authorise its own request, and neither can the AI planner -- it has no
#: access to any tool that writes an approval record.
ApprovalSource = Literal["cli_interactive", "cli_flag", "replay_confirmed"]
