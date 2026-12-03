"""Input-side contracts: raw file inspection and normalised datasets.

No client schema is assumed. A file is inspected generically; the AI decides
what the columns mean; Python then extracts the values deterministically and
keeps a reference back to the originating sheet, row and column.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from domain.models.common import Units


class ColumnProfile(BaseModel):
    """What a single column of a sheet looks like, so the AI can interpret it."""

    model_config = ConfigDict(extra="forbid")

    index: int
    header: str | None = None
    non_empty: int = 0
    inferred_type: Literal["number", "text", "date", "mixed", "empty"] = "empty"
    sample_values: list[Any] = Field(default_factory=list)
    numeric_min: float | None = None
    numeric_max: float | None = None


class SheetInspection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    rows: int = 0
    columns: int = 0
    header_row: int | None = Field(
        default=None, description="1-based row index of the most likely header row."
    )
    header_candidates: list[int] = Field(default_factory=list)
    merged_cells: list[str] = Field(default_factory=list)
    preamble: list[list[Any]] = Field(
        default_factory=list, description="Rows above the header, often project metadata."
    )
    column_profiles: list[ColumnProfile] = Field(default_factory=list)
    unit_hints: list[str] = Field(default_factory=list)
    values_complete: bool = Field(
        default=False,
        description=(
            "True when the column sample_values are the whole sheet, not a "
            "sample. Reading or normalising it again returns nothing new."
        ),
    )


class FileInspection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    format: Literal["xlsx", "csv", "json", "txt", "docx", "xls", "pdf", "dxf", "dwg", "image"]
    size_bytes: int = 0
    sheets: list[SheetInspection] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class FieldMapping(BaseModel):
    """One normalised field and the source column it is read from."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(pattern=r"^[a-z][a-z0-9_]{0,30}$")
    source_header: str | None = None
    source_column_index: int | None = None
    kind: Literal["number", "text"] = "number"
    nullable: bool = Field(default=False, description="Keep a blank cell as null.")
    #: What the field is for. "identifier" fields are checked for duplicates;
    #: "coordinate" and "dimension" fields must be present on every record.
    role: Literal["identifier", "coordinate", "dimension", "label", "other"] = "other"
    scale: float = Field(
        default=1.0, gt=0,
        description="Deterministic unit conversion, e.g. 1000 for metres to millimetres.",
    )

    @model_validator(mode="before")
    @classmethod
    def _accept_synonyms(cls, data: Any) -> Any:
        """Accept the natural synonyms for the two key names.

        "source"/"target" is the obvious way to describe a column mapping, and
        rejecting it only costs a retry. The canonical names still win.
        """
        if isinstance(data, dict):
            if "source" in data and "source_header" not in data:
                data["source_header"] = data.pop("source")
            if "target" in data and "field" not in data:
                data["field"] = data.pop("target")
            if "name" in data and "field" not in data:
                data["field"] = data.pop("name")
        return data

    def resolve_index(self, headers: list[str]) -> int:
        if self.source_column_index is not None:
            return self.source_column_index
        if self.source_header is None:
            raise ValueError(f"field {self.field!r} has neither header nor column index")
        for i, h in enumerate(headers):
            if str(h).strip().lower() == self.source_header.strip().lower():
                return i
        raise ValueError(
            f"field {self.field!r}: header {self.source_header!r} not found in {headers}"
        )


class DatasetRecord(BaseModel):
    model_config = ConfigDict(extra="allow")

    #: 1-based row number in the source sheet, kept for provenance.
    source_row: int


class SkippedRow(BaseModel):
    """A source row that did not become geometry, and why."""

    model_config = ConfigDict(extra="forbid")

    source_row: int
    field: str
    reason: str
    raw_value: Any = None


class NormalizedDataset(BaseModel):
    """Deterministically extracted data, with provenance preserved."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,30}$")
    source_file: str
    sheet: str
    header_row: int
    units: Units = "mm"
    fields: list[FieldMapping]
    records: list[dict[str, Any]] = Field(default_factory=list)
    #: The source cell values behind each retained record, before coercion,
    #: scaling or formatting, keyed by ``source_row``. Kept so source-data
    #: integrity can be proven against the file rather than against the
    #: normalised copy of it. Written by the normaliser; never by the AI.
    raw_records: list[dict[str, Any]] = Field(default_factory=list)
    #: Rows the mapping could not read. Never silently discarded: these are
    #: surfaced as a validation error and as a requirement contradiction.
    skipped: list[SkippedRow] = Field(default_factory=list)
    #: Values the mapping produced more than once, per identifier field.
    duplicate_identifiers: dict[str, list[str]] = Field(default_factory=dict)
    #: Deterministic conversions applied, for the provenance record.
    conversions: dict[str, float] = Field(default_factory=dict)
    transformations: list[dict[str, Any]] = Field(default_factory=list)
    excluded_source_rows: list[int] = Field(default_factory=list)
    presentation_fields: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_skipped_rows(cls, data: Any) -> Any:
        """Read datasets written before skip reasons were recorded.

        Plan replay has to keep working for jobs already on disk, so a legacy
        ``skipped_rows: [7, 9]`` becomes skip records with an unknown reason
        rather than failing to load.
        """
        if isinstance(data, dict) and "skipped_rows" in data:
            legacy = data.pop("skipped_rows") or []
            data.setdefault(
                "skipped",
                [
                    {"source_row": int(row), "field": "?", "reason": "recorded before reasons were kept"}
                    for row in legacy
                ],
            )
        return data

    @property
    def field_names(self) -> list[str]:
        return [f.field for f in self.fields]

    @property
    def raw_by_source_row(self) -> dict[int, dict[str, Any]]:
        """Raw source cells per source row, for integrity verification."""
        return {int(row["source_row"]): row for row in self.raw_records
                if row.get("source_row") is not None}

    @property
    def scales(self) -> dict[str, float]:
        return {f.field: f.scale for f in self.fields}

    @property
    def kinds(self) -> dict[str, str]:
        return {f.field: f.kind for f in self.fields}

    @property
    def skipped_rows(self) -> list[int]:
        return sorted({s.source_row for s in self.skipped})

    def summary(self, sample: int = 3) -> dict[str, Any]:
        numeric_ranges = {}
        for mapping in self.fields:
            if mapping.kind != "number":
                continue
            numbers = [value for row in self.records
                       if isinstance(value := row.get(mapping.field), (int, float))]
            if numbers:
                numeric_ranges[mapping.field] = {"min": min(numbers), "max": max(numbers)}
        return {
            "name": self.name,
            "source_file": self.source_file,
            "sheet": self.sheet,
            "header_row": self.header_row,
            "units": self.units,
            "fields": self.field_names,
            "record_count": len(self.records),
            "numeric_ranges": numeric_ranges,
            "skipped_rows": self.skipped_rows,
            "skipped_detail": [s.model_dump() for s in self.skipped[:5]],
            "duplicate_identifiers": self.duplicate_identifiers,
            "conversions": self.conversions,
            "excluded_source_row_count": len(self.excluded_source_rows),
            "presentation_fields": self.presentation_fields,
            "sample_records": self.records[:sample],
        }
