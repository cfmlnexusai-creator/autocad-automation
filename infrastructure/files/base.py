"""Shared file-inspection machinery.

Readers expose a file as "sheets of rows" regardless of format, so the AI sees
one consistent shape for .xlsx, .csv and .json, and so adding a format later
means adding a reader rather than touching anything above.
"""

from __future__ import annotations

import re
from typing import Any, Protocol, runtime_checkable

from domain.models import ColumnProfile, FileInspection, SheetInspection

#: Tokens that hint at the units a file is drawn in.
UNIT_PATTERNS = {
    "mm": re.compile(r"\b(mm|millimet(er|re)s?)\b", re.I),
    "cm": re.compile(r"\b(cm|centimet(er|re)s?)\b", re.I),
    "m": re.compile(r"\b(m|met(er|re)s?)\b"),
    "in": re.compile(r"\b(in|inch(es)?|\")", re.I),
    "ft": re.compile(r"\b(ft|feet|foot|')\b", re.I),
}

MAX_PROFILE_SAMPLES = 5
MAX_HEADER_SCAN_ROWS = 15


@runtime_checkable
class FileReader(Protocol):
    format: str

    def inspect(self, path: str) -> FileInspection: ...

    def sheet_names(self, path: str) -> list[str]: ...

    def rows(self, path: str, sheet: str | None = None) -> list[list[Any]]: ...


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def row_is_blank(row: list[Any]) -> bool:
    return all(is_blank(c) for c in row)


def as_number(value: Any) -> float | None:
    """Best-effort numeric read. Never guesses: returns None if it is not a number."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def detect_unit_hints(values: list[Any]) -> list[str]:
    text = " ".join(str(v) for v in values if not is_blank(v))
    return [unit for unit, pattern in UNIT_PATTERNS.items() if pattern.search(text)]


def find_header_candidates(rows: list[list[Any]], limit: int = 3) -> list[int]:
    """1-based indices of rows that look like a header.

    A header row is entirely non-numeric, has at least two labels, and is
    followed by a row containing numbers. Deliberately heuristic and
    deliberately not authoritative -- the AI makes the final call, and
    ``get_normalized_data`` takes the header row as an explicit argument.
    """
    candidates: list[int] = []
    for index in range(min(len(rows), MAX_HEADER_SCAN_ROWS)):
        row = rows[index]
        present = [c for c in row if not is_blank(c)]
        if len(present) < 2:
            continue
        if any(as_number(c) is not None for c in present):
            continue  # a row with numbers in it is data, not a header
        following = rows[index + 1] if index + 1 < len(rows) else []
        if any(as_number(c) is not None for c in following):
            candidates.append(index + 1)
            if len(candidates) >= limit:
                break
    return candidates


def profile_columns(
    rows: list[list[Any]], header_row: int | None
) -> list[ColumnProfile]:
    """Describe each column: header, type, range and a few sample values."""
    if not rows:
        return []
    width = max(len(r) for r in rows)
    headers = rows[header_row - 1] if header_row and header_row <= len(rows) else []
    body = rows[header_row:] if header_row else rows

    profiles: list[ColumnProfile] = []
    for index in range(width):
        values = [r[index] if index < len(r) else None for r in body]
        present = [v for v in values if not is_blank(v)]
        numbers = [n for n in (as_number(v) for v in present) if n is not None]

        if not present:
            inferred = "empty"
        elif len(numbers) == len(present):
            inferred = "number"
        elif numbers:
            inferred = "mixed"
        else:
            inferred = "text"

        header = headers[index] if index < len(headers) else None
        profiles.append(
            ColumnProfile(
                index=index,
                header=None if is_blank(header) else str(header).strip(),
                non_empty=len(present),
                inferred_type=inferred,  # type: ignore[arg-type]
                sample_values=[_jsonable(v) for v in present[:MAX_PROFILE_SAMPLES]],
                numeric_min=min(numbers) if numbers else None,
                numeric_max=max(numbers) if numbers else None,
            )
        )
    return profiles


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def build_sheet_inspection(
    name: str,
    rows: list[list[Any]],
    merged: list[str] | None = None,
    header_hint: int | None = None,
) -> SheetInspection:
    """`header_hint` is for formats where the reader knows the header row.

    JSON tables, for instance, are built with their keys as row 1, so guessing
    would only ever be wrong.
    """
    candidates = find_header_candidates(rows)
    if header_hint:
        candidates = [header_hint] + [c for c in candidates if c != header_hint]
    header_row = candidates[0] if candidates else None
    preamble = [[_jsonable(c) for c in r] for r in rows[: (header_row - 1) if header_row else 0]]
    flat_preamble = [c for r in preamble for c in r]
    header_cells = rows[header_row - 1] if header_row else []

    profiles = profile_columns(rows, header_row)
    data_rows = max(len(rows) - (header_row or 0), 0)
    # Complete only when the samples really do account for every data row in
    # every column. A sheet with more rows than MAX_PROFILE_SAMPLES, or with a
    # column holding blanks the samples skip, is still a sample.
    values_complete = bool(profiles) and data_rows <= MAX_PROFILE_SAMPLES and all(
        len(column.sample_values) >= min(column.non_empty, data_rows)
        for column in profiles
    )

    return SheetInspection(
        name=name,
        rows=len(rows),
        columns=max((len(r) for r in rows), default=0),
        header_row=header_row,
        header_candidates=candidates,
        merged_cells=merged or [],
        preamble=preamble[:10],
        column_profiles=profiles,
        unit_hints=detect_unit_hints(flat_preamble + list(header_cells)),
        values_complete=values_complete,
    )


def jsonable_rows(rows: list[list[Any]]) -> list[list[Any]]:
    return [[_jsonable(c) for c in row] for row in rows]
