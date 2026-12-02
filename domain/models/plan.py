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
        for requirement in data["requirements"]:
            if requirement["table"] is None:
                del requirement["table"]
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


#: Who may authorise a drawing. There is deliberately no "api" source: a caller
#: cannot authorise its own request, and neither can the AI planner -- it has no
#: access to any tool that writes an approval record.
ApprovalSource = Literal["cli_interactive", "cli_flag", "replay_confirmed"]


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
