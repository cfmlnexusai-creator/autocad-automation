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

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from domain.models.operations import SINGLE_PRIMITIVE_OPERATIONS

RequirementKind = Literal[
    "geometry",
    "annotation",
    "dimension",
    "layer",
    "data_coverage",
    "presentation",
    "other",
]

#: How a requirement's satisfaction was established. ``capability_invariant``
#: means the engine proved it from source provenance rather than from a count.
VerificationMethod = Literal[
    "deterministic", "capability_invariant", "ai_assisted", "manual"
]

#: Invariants a data-driven operation guarantees and the engine verifies for
#: itself. Declaring one is optional: Python recognises the common phrasings
#: and resolves the invariant deterministically when the planner omits it.
InvariantName = Literal[
    "source_value_preservation",
    "source_order_preserved",
    "record_coverage",
    "no_duplicate_records",
    "no_fabricated_values",
    "text_fits_cell",
]

CoverageMode = Literal["every_record", "distinct_values", "at_least_one"]


#: The bare nouns that name a primitive kind. A drawing vocabulary word maps to
#: exactly one primitive, so translating it changes nothing about what is
#: counted.
_PRIMITIVE_NOUNS = {
    "rectangle": "draw_rectangle",
    "circle": "draw_circle",
    "line": "draw_line",
    "polyline": "draw_polyline",
    "arc": "draw_arc",
    "text": "add_text",
    "dimension": "add_dimension",
    "layer": "create_layer",
    "ellipse": "draw_ellipse",
    "hatch": "add_hatch",
    "mtext": "add_mtext",
    "insert": "insert_block",
}


def _build_synonyms() -> dict[str, str]:
    """Spellings that unambiguously name one primitive kind.

    The planner reaches for the operation type it used
    (``draw_rectangles_from_data``) or the bare noun (``rectangle``). Each names
    exactly one primitive, so each is translated rather than rejected -- three
    rounds of "unsupported primitive filters ['rectangle']" taught the model
    nothing, because the message never said what was supported.

    The operation half of this table is derived from
    ``SINGLE_PRIMITIVE_OPERATIONS``, so an operation that expands into several
    primitive kinds can never become an alias for one of them. Aliasing
    ``draw_table_from_data`` to ``add_text`` would count a table's cells and
    silently ignore every missing border; it is therefore not in the table, and
    cannot be added by accident.
    """
    synonyms: dict[str, str] = {}
    for noun, kind in _PRIMITIVE_NOUNS.items():
        synonyms[noun] = kind
        synonyms[noun + "s"] = kind
    for operation, kind in SINGLE_PRIMITIVE_OPERATIONS.items():
        # An operation whose own name is already the primitive kind adds nothing.
        if operation != kind:
            synonyms[operation] = kind
    return synonyms


PRIMITIVE_KIND_SYNONYMS = _build_synonyms()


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
            "Primitive kinds that count toward this requirement. One of "
            "draw_line, draw_polyline, draw_rectangle, draw_circle, draw_arc, "
            "add_text, add_dimension -- the expanded primitive, not the "
            'operation type. Set it whenever several operation types serve one '
            "requirement -- without it, five grid bubbles can disguise a missing "
            "grid line."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _canonical_entity_kinds(cls, data: Any) -> Any:
        """Translate an operation type or a bare noun into its primitive kind.

        ``draw_rectangles_from_data`` and ``rectangle`` each name exactly one
        primitive kind, so the meaning is unambiguous and nothing is guessed.
        An unrecognised value is left alone and reported with the valid list.
        """
        if isinstance(data, dict) and isinstance(data.get("entity_kinds"), list):
            data = dict(data)
            data["entity_kinds"] = [
                PRIMITIVE_KIND_SYNONYMS.get(str(kind).strip().lower(), kind)
                for kind in data["entity_kinds"]
            ]
        return data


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
    origin_anchor: Literal["bottom_left", "top_left"] | None = None
    column_widths: list[float] | None = None
    row_height: float | None = Field(default=None, gt=0)
    text_height: float | None = Field(default=None, gt=0)
    full_grid: bool = False
    source_record_count: int | None = Field(default=None, ge=0)


class Requirement(BaseModel):
    """One thing the user asked for, stated atomically."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^R[0-9]{1,3}$", description="R1, R2, R3 ...")
    text: str = Field(min_length=3, max_length=300,
                      description="Concise acceptance criterion, not the complete user prompt.")
    kind: RequirementKind = "other"
    origin: Literal["prompt", "input_file", "standard"] = "prompt"
    mandatory: bool = True
    table: TableRequirement | None = None
    invariant: InvariantName | None = Field(
        default=None,
        description=(
            "Set this when the requirement asserts a property of the drawing "
            "process rather than countable content -- for example preserving "
            "source values exactly. Python verifies it against the source file "
            "itself, so no operation needs to claim it in satisfies. Leave it "
            "null if unsure: the engine recognises the usual phrasings anyway."
        ),
    )
    coverage: CoverageSpec | None = Field(
        default=None,
        description=(
            "Add this whenever the requirement is countable against a dataset. "
            "It turns 'draw every column' and 'a grid line per axis' from a claim "
            "into an arithmetic check. Leave it null when the requirement already "
            "carries a table rule."
        ),
    )

    @model_validator(mode="after")
    def _drop_redundant_coverage(self) -> "Requirement":
        """Remove a coverage rule a table rule already proves.

        A table requirement often arrives with ``every_record`` coverage on the
        same dataset as well. That says nothing the table rule does not say
        more precisely -- the table check compares every cell against its
        source record -- so it is dropped rather than rejected. Two submissions
        of the same plan were lost to "use the table rule alone", a message
        that never said which field to change.

        Coverage naming a *different* dataset is a genuine disagreement and is
        kept, so the submission check can report it.
        """
        if self.table is not None and self.coverage is not None:
            if (self.coverage.dataset == self.table.dataset
                    and self.coverage.mode == "every_record"):
                object.__setattr__(self, "coverage", None)
        return self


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
    #: The capability invariant that settled this requirement, if any.
    invariant: str | None = None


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
    #: Hatches that fill over closed geometry nobody declared as an island, so
    #: the drawing shows material where the part has a void.
    hatch_voids: list[dict] = Field(default_factory=list)
    #: Capability invariants verified from source provenance: operation type,
    #: dataset, source record, source field, expected and actual value.
    invariants: list[dict] = Field(default_factory=list)
    #: Quantities a mandatory requirement states that no geometry drawn for it
    #: expresses. Advisory: it is precise enough to act on and not yet precise
    #: enough to gate on, because a stated size that happens to equal an
    #: incidental side length is credited.
    stated_values: list[dict] = Field(default_factory=list)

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

    def signature(self) -> frozenset:
        """Identity of this failure, so a correction making no progress stops.

        Includes the stated-value findings: without them, two rounds of the
        same unrealised dimension would read as two different failures and the
        loop would keep paying for another attempt.

        It also has to include the hatch voids, and by which operations rather
        than how many. Without that, a round that declared two of three
        islands changed nothing the signature could see, so a strictly better
        plan was rejected as a repeat and the drawing was abandoned with faults
        that had already been fixed.
        """
        return frozenset(
            [(item.requirement_id, item.status, item.note)
             for item in self.coverage if item.mandatory and item.status != "satisfied"]
            + [(finding["requirement_id"], "stated_value",
                ",".join(f"{value:g}" for value in finding["missing"]))
               for finding in self.stated_values]
            + [(finding["operation_id"], "hatch_void",
                ",".join(sorted({void["operation_id"]
                                 for void in finding["undeclared_voids"]})))
               for finding in self.hatch_voids]
        )

    @property
    def undeclared_void_count(self) -> int:
        """Voids a hatch covers, counted individually.

        Counting the findings instead would rank a hatch over eleven
        undeclared holes level with one over a single hole, and a correction
        that fixed ten of them would read as no progress at all.
        """
        return sum(len(finding["undeclared_voids"]) for finding in self.hatch_voids)

    def progress(self) -> tuple[int, int, int, int, int]:
        return (sum(item.mandatory for item in self.satisfied), -len(self.contradictions),
                -sum(item.mandatory for item in self.gaps), -len(self.stated_values),
                -self.undeclared_void_count)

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
            label = item.status
            if item.invariant:
                # Say plainly that this verdict came from the source file, so a
                # revision does not try to fix it by editing metadata.
                label = f"{item.status}, capability invariant {item.invariant}"
            lines.append(f"- {item.requirement_id} [{label}]{detail}: {item.text}")
            if item.note:
                lines.append(f"    {item.note}")
            for line in item.evidence[:3]:
                lines.append(f"    evidence: {line}")
            if item.operation_ids:
                lines.append(f"    Claiming operations: {item.operation_ids}")
        for finding in self.hatch_voids:
            lines.append(
                f"- {finding['operation_id']} [hatch covers undeclared voids]: "
                f"{finding['message']}"
            )
            for void in finding["undeclared_voids"][:6]:
                lines.append(
                    f"    {void['operation_id']} ({void['kind']} on "
                    f"{void['layer']}) lies inside the hatch boundary"
                )
            named = sorted({void["operation_id"]
                            for void in finding["undeclared_voids"]})
            lines.append(
                "    Set this hatch's `island_operations` to "
                f"{named}. That names the operations whose outlines are the "
                "voids, and the engine resolves them during expansion -- which "
                "is the only way to island geometry it places itself, such as "
                "an array of holes whose positions are not in your plan. Do not "
                "remove the hatch or shrink its boundary to silence this: the "
                "section still needs its fill."
            )
        for finding in self.stated_values:
            lines.append(
                f"- {finding['requirement_id']} [stated value not drawn]: "
                f"{finding['text']}"
            )
            lines.append(
                # The correction path holds the requirement contract fixed, so
                # offering to restate the requirement sent the planner into
                # resubmitting a plan that was rejected for changing it.
                "    Fix the geometry so it expresses the stated value. The "
                "requirements are fixed during a correction, so this is resolved "
                "by changing the operations, not the requirement text."
            )
            lines.append(f"    {finding['note']}")
            if finding.get("matched"):
                lines.append(
                    "    Values that were found: "
                    + ", ".join(f"{value} as {how}"
                                for value, how in sorted(finding["matched"].items()))
                )
            lines.append(f"    Claiming operations: {finding['operation_ids']}")
        for problem in self.contradictions:
            lines.append(f"- contradiction: {problem}")
        return "\n".join(lines)
