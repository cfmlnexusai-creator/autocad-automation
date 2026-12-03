"""Input-side validation. Runs before the AI sees anything."""

from __future__ import annotations

import math
from pathlib import Path

from domain.exceptions import InputValidationError
from domain.models import NormalizedDataset, ValidationIssue, ValidationReport

SUPPORTED_SUFFIXES = {".xlsx", ".xlsm", ".csv", ".json", ".txt", ".docx", ".xls", ".pdf", ".dxf", ".dwg", ".png", ".jpg", ".jpeg"}
MAX_FILE_BYTES = 50 * 1024 * 1024


def validate_input_file(path: str | Path) -> list[str]:
    """Raise if the file cannot be used at all; return soft warnings."""
    file = Path(path)
    warnings: list[str] = []

    if not file.is_file():
        raise InputValidationError("Input file not found.", details={"path": str(file)})
    suffix = file.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise InputValidationError(
            f"Unsupported input format {suffix!r}.",
            details={"path": str(file), "supported": sorted(SUPPORTED_SUFFIXES)},
        )
    size = file.stat().st_size
    if size == 0:
        raise InputValidationError("Input file is empty.", details={"path": str(file)})
    if size > MAX_FILE_BYTES:
        raise InputValidationError(
            f"Input file is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.",
            details={"path": str(file), "size_bytes": size},
        )
    if size > 5 * 1024 * 1024:
        warnings.append(f"{file.name} is {size / 1024 / 1024:.1f} MB; inspection will be sampled")
    return warnings


def validate_dataset(dataset: NormalizedDataset) -> ValidationReport:
    """Check extracted values before they are allowed to become geometry."""
    issues: list[ValidationIssue] = []

    if not dataset.records:
        issues.append(
            ValidationIssue(
                severity="error", code="DATASET_EMPTY",
                message=f"dataset {dataset.name!r} extracted no rows",
            )
        )

    numeric_fields = [f for f in dataset.fields if f.kind == "number"]
    for index, record in enumerate(dataset.records):
        for mapping in numeric_fields:
            field = mapping.field
            value = record.get(field)
            if value is None:
                if mapping.nullable:
                    continue
                issues.append(
                    ValidationIssue(
                        severity="error", code="MISSING_VALUE",
                        message=f"row {record.get('source_row', index)}: {field!r} is empty",
                    )
                )
            elif not math.isfinite(float(value)):
                issues.append(
                    ValidationIssue(
                        severity="error", code="NON_FINITE_VALUE",
                        message=f"row {record.get('source_row', index)}: {field!r} is not a number",
                    )
                )

    # Source data the user supplied that did not survive the mapping is an
    # error, not a footnote: the drawing would silently omit it.
    for skip in dataset.skipped[:20]:
        issues.append(
            ValidationIssue(
                severity="error", code="SOURCE_ROW_SKIPPED",
                message=(
                    f"row {skip.source_row} was dropped: field {skip.field!r} is "
                    f"{skip.reason}"
                    + (f" ({skip.raw_value!r})" if skip.raw_value is not None else "")
                ),
            )
        )
    if len(dataset.skipped) > 20:
        issues.append(
            ValidationIssue(
                severity="error", code="SOURCE_ROWS_SKIPPED",
                message=f"{len(dataset.skipped)} source rows were dropped in total",
            )
        )

    for field, values in dataset.duplicate_identifiers.items():
        issues.append(
            ValidationIssue(
                severity="error", code="DUPLICATE_IDENTIFIER",
                message=f"identifier field {field!r} repeats: {values[:10]}",
            )
        )

    for mapping in dataset.fields:
        if (mapping.source_header is None and mapping.source_column_index is None
                and mapping.field not in dataset.presentation_fields
                and not any(step.get("output") == mapping.field for step in dataset.transformations)):
            issues.append(
                ValidationIssue(
                    severity="error", code="AMBIGUOUS_MAPPING",
                    message=f"field {mapping.field!r} names no source column",
                )
            )
        if mapping.scale != 1.0:
            issues.append(
                ValidationIssue(
                    severity="warning", code="UNIT_CONVERSION_APPLIED",
                    message=(
                        f"field {mapping.field!r} is multiplied by {mapping.scale:g} "
                        f"(source column {mapping.source_header or mapping.source_column_index!r})"
                    ),
                )
            )

    return ValidationReport(
        job_id="-",
        plan_hash="-",
        passed=not any(i.severity == "error" for i in issues),
        checks_run=[
            "dataset_not_empty",
            "numeric_values_present",
            "numeric_values_finite",
            "no_source_rows_skipped",
            "no_duplicate_identifiers",
            "mappings_resolve_to_a_column",
            "unit_conversions_recorded",
        ],
        issues=issues,
    )
