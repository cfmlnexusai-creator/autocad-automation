"""Deterministic extraction of a normalised dataset.

The AI decides *what the columns mean*; this module does the reading. Values
are copied, never invented, and every record keeps the source row it came from.
"""

from __future__ import annotations

from typing import Any

from domain.exceptions import InputValidationError
from domain.models import FieldMapping, NormalizedDataset, SkippedRow, Units
from infrastructure.files.base import as_number, is_blank, row_is_blank
from infrastructure.logging.setup import get_logger

log = get_logger("files.normalizer")


def _jsonable(value: Any) -> Any:
    """Keep a raw cell exactly as read, in a form that survives round-tripping."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def normalize(
    *,
    name: str,
    source_file: str,
    sheet: str,
    rows: list[list[Any]],
    header_row: int,
    fields: list[FieldMapping],
    units: Units = "mm",
    first_data_row: int | None = None,
    max_rows: int | None = None,
) -> NormalizedDataset:
    if header_row < 1 or header_row > len(rows):
        raise InputValidationError(
            f"header_row {header_row} is outside the sheet (1..{len(rows)}).",
            details={"file": source_file, "sheet": sheet},
        )
    if not fields:
        raise InputValidationError("No field mappings were given.", details={"dataset": name})

    headers = [("" if is_blank(c) else str(c).strip()) for c in rows[header_row - 1]]

    try:
        indices = {f.field: f.resolve_index(headers) for f in fields}
    except ValueError as exc:
        raise InputValidationError(
            str(exc), details={"dataset": name, "sheet": sheet, "headers": headers}
        ) from exc

    kinds = {f.field: f.kind for f in fields}
    scales = {f.field: f.scale for f in fields}
    nullable = {f.field for f in fields if f.nullable}

    start = first_data_row or (header_row + 1)
    records: list[dict[str, Any]] = []
    raw_records: list[dict[str, Any]] = []
    skipped: list[SkippedRow] = []
    excluded: list[int] = []

    for offset, row in enumerate(rows[start - 1 :], start=start):
        if row_is_blank(row):
            continue
        if max_rows is not None and len(records) >= max_rows:
            excluded.append(offset)
            continue

        record: dict[str, Any] = {"source_row": offset}
        # The untouched source cells behind this record. Verification compares
        # what was drawn against these, not against the normalised values.
        raw_record: dict[str, Any] = {"source_row": offset}
        problem: SkippedRow | None = None
        for field, index in indices.items():
            raw = row[index] if index < len(row) else None
            raw_record[field] = _jsonable(raw)
            if field in nullable and is_blank(raw):
                record[field] = None
                continue
            if kinds[field] == "number":
                value = as_number(raw)
                if value is None:
                    # A value that cannot be read is never guessed at, defaulted
                    # or interpolated. The row is dropped and the reason kept.
                    problem = SkippedRow(
                        source_row=offset,
                        field=field,
                        reason="blank" if is_blank(raw) else "not a number",
                        raw_value=None if raw is None else str(raw)[:60],
                    )
                    break
                record[field] = value * scales[field]
            else:
                if is_blank(raw):
                    problem = SkippedRow(
                        source_row=offset, field=field, reason="blank", raw_value=None
                    )
                    break
                record[field] = str(raw).strip()

        if problem is None:
            records.append(record)
            raw_records.append(raw_record)
        else:
            skipped.append(problem)

    # Duplicate identifiers make a drawing ambiguous: two entities that claim to
    # be the same thing. Detected, never resolved silently.
    duplicates: dict[str, list[str]] = {}
    for mapping in fields:
        if mapping.role != "identifier":
            continue
        seen: dict[str, int] = {}
        for record in records:
            key = str(record.get(mapping.field))
            seen[key] = seen.get(key, 0) + 1
        repeated = sorted(k for k, n in seen.items() if n > 1)
        if repeated:
            duplicates[mapping.field] = repeated[:20]

    conversions = {m.field: m.scale for m in fields if m.scale != 1.0}

    log.info(
        "dataset %s: %d records from %s/%s (%d skipped, %d duplicate id groups)",
        name, len(records), source_file, sheet, len(skipped), len(duplicates),
        extra={
            "data": {
                "dataset": name,
                "records": len(records),
                "skipped": len(skipped),
                "duplicates": duplicates,
                "conversions": conversions,
            }
        },
    )

    return NormalizedDataset(
        name=name,
        source_file=source_file,
        sheet=sheet,
        header_row=header_row,
        units=units,
        fields=fields,
        records=records,
        raw_records=raw_records,
        skipped=skipped[:200],
        duplicate_identifiers=duplicates,
        conversions=conversions,
        excluded_source_rows=excluded,
    )
