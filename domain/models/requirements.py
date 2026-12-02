"""Requirement completeness.

Plan validity and CAD execution both answer "did we draw what the plan said?".
Neither answers "did the plan say what the user asked for?". POC 1 passed both
while silently omitting grid lines on two of four axes.

These contracts close that gap. The AI extracts the requirements it believes it
was given and declares which operations satisfy each one; Python then checks
those claims. Where a requirement carries a ``coverage`` rule the check is
arithmetic and binding. Where it does not, the claim is marked as needing
semantic review and is never silently treated as proven.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RequirementKind = Literal[
    "geometry",
    "annotation",
    "dimension",
    "layer",
    "data_coverage",
    "presentation",
    "other",
]

#: How a requirement's satisfaction was established.
VerificationMethod = Literal["deterministic", "ai_assisted", "manual"]

CoverageMode = Literal["every_record", "distinct_values", "at_least_one"]


class CoverageSpec(BaseModel):
    """A countable assertion about a requirement, checkable by arithmetic.

    ``every_record``    one entity per dataset row (every column drawn, every
                        hole drilled, every tag placed).
    ``distinct_values`` one entity per distinct value of a field (a grid line
                        per column axis -- the check POC 1 needed).
    ``at_least_one``    the requirement needs at least one satisfying entity.
    """

    model_config = ConfigDict(extra="forbid")

    dataset: str
    mode: CoverageMode = "every_record"
    field: str | None = Field(
        default=None, description="Field to count distinct values of, for distinct_values."
    )
    tolerance: float = Field(
        default=1.0, gt=0, description="Values within this distance count as the same."
    )
    entity_kinds: list[str] | None = Field(
        default=None,
        description=(
            "Primitive kinds that count toward this requirement, e.g. "
            '["draw_line"]. Set it whenever several operation types serve one '
            "requirement -- without it, five grid bubbles can disguise a missing "
            "grid line."
        ),
    )


class TableRequirement(BaseModel):
    """Requested table content, checked against the expanded drawing."""

    model_config = ConfigDict(extra="forbid")

    dataset: str
    fields: list[str] = Field(min_length=1, description="Requested fields in display order.")
    headings: list[str] | None = None
    title: str | None = None
    subtitle: str | None = None
    allow_subset: bool = Field(default=False, description="The user explicitly requested a subset.")
    origin: tuple[float, float] | None = None
    column_widths: list[float] | None = None
    row_height: float | None = Field(default=None, gt=0)
    text_height: float | None = Field(default=None, gt=0)
    full_grid: bool = False


class Requirement(BaseModel):
    """One thing the user asked for, stated atomically."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^R[0-9]{1,3}$", description="R1, R2, R3 ...")
    text: str = Field(min_length=3, max_length=300)
    kind: RequirementKind = "other"
    origin: Literal["prompt", "input_file", "standard"] = "prompt"
    mandatory: bool = True
    table: TableRequirement | None = None
    coverage: CoverageSpec | None = Field(
        default=None,
        description=(
            "Add this whenever the requirement is countable against a dataset. "
            "It turns 'draw every column' and 'a grid line per axis' from a claim "
            "into an arithmetic check."
        ),
    )


class RequirementCoverage(BaseModel):
    """The verdict on one requirement."""

    model_config = ConfigDict(extra="forbid")

    requirement_id: str
    text: str
    kind: RequirementKind
    mandatory: bool
    status: Literal["satisfied", "partial", "missing", "unverifiable"]
    method: VerificationMethod
    operation_ids: list[str] = Field(default_factory=list)
    expected: int | None = None
    actual: int | None = None
    evidence: list[str] = Field(default_factory=list)
    note: str | None = None


class RequirementReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    plan_hash: str
    #: True only when every mandatory requirement is satisfied and nothing is
    #: left needing semantic review.
    passed: bool
    deterministic_only: bool = Field(
        default=True, description="False once an AI-assisted pass has contributed."
    )
    semantic_context: dict[str, str | None] | None = None
    coverage: list[RequirementCoverage] = Field(default_factory=list)
    unmapped_operations: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    #: Per-table cell-level findings. Entity counts cannot show that a table
    #: holds the right values in the right places, so tables are checked
    #: against their source records directly.
    table_integrity: list[dict] = Field(default_factory=list)

    @property
    def satisfied(self) -> list[RequirementCoverage]:
        return [c for c in self.coverage if c.status == "satisfied"]

    @property
    def gaps(self) -> list[RequirementCoverage]:
        return [c for c in self.coverage if c.status in ("partial", "missing")]

    @property
    def unverifiable(self) -> list[RequirementCoverage]:
        return [c for c in self.coverage if c.status == "unverifiable"]

    def counts(self) -> dict[str, int]:
        out = {"satisfied": 0, "partial": 0, "missing": 0, "unverifiable": 0}
        for item in self.coverage:
            out[item.status] += 1
        return out

    def as_feedback(self) -> str:
        """Rendered for the AI when a plan has to be completed."""
        lines = []
        for item in self.unverifiable:
            lines.append(
                f"- {item.requirement_id} [no coverage rule]: {item.text}. Add a "
                "`coverage` rule if this is countable, so it can be verified."
            )
        for item in self.gaps:
            detail = ""
            if item.expected is not None:
                detail = f" (expected {item.expected}, found {item.actual})"
            lines.append(f"- {item.requirement_id} [{item.status}]{detail}: {item.text}")
            if item.note:
                lines.append(f"    {item.note}")
        for problem in self.contradictions:
            lines.append(f"- contradiction: {problem}")
        return "\n".join(lines)
