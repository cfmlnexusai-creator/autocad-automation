"""JSON reader.

Arrays of objects become record sheets. Every named nested object also gets a
one-record sheet, so the fields describing a single component can be used
together. The key/value metadata sheet preserves the original scalar lookup
behaviour.

An engineering JSON is written for a person, not for this reader: a component
is a named object and a position is a short array inside it. A bearing-plate
file whose ``plate``, ``bolt_group``, ``central_boss`` and ``drainage_slot``
objects each held a coordinate array produced no component sheet at all,
because a nested array disqualified the object. The whole file reached the
model as a thirty-row key/value list, and planning spent twenty-two tool calls
trying to normalise properties into records before giving up. So:

* a nested object becomes a one-record sheet whatever it contains;
* a short numeric array becomes one scalar column per ordinate, suffixed
  ``_x``, ``_y``, ``_z``, which is what makes a stated position usable as two
  numeric fields rather than as a string;
* a list of scalars becomes its own sheet, so the general notes in a drawing
  file can be read as rows.

Anything longer or mixed stays JSON text. Guessing further would invent
structure the file does not have.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from domain.exceptions import InputValidationError
from domain.models import FileInspection
from infrastructure.files.base import build_sheet_inspection

MAX_ROWS = 20_000
META_SHEET = "metadata"
#: Ordinate suffixes for a short numeric array. Two or three values are a
#: point; beyond that the position of a value carries no agreed meaning.
AXES = ("x", "y", "z")


def _load(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputValidationError(
            f"Could not read JSON: {exc}", details={"path": str(path)}
        ) from exc


def _is_point(value: Any) -> bool:
    return (
        isinstance(value, list)
        and 2 <= len(value) <= len(AXES)
        and all(isinstance(item, (int, float)) and not isinstance(item, bool)
                for item in value)
    )


def _expand(key: str, value: Any) -> list[tuple[str, Any]]:
    """One or more (column, value) pairs for a single property.

    A short numeric array is spread across ordinate columns; everything else
    keeps its own name and is reduced to one scalar.
    """
    if _is_point(value):
        return [(f"{key}_{AXES[index]}", float(item)) for index, item in enumerate(value)]
    return [(key, _scalar(value))]


def _flatten(record: dict) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in record.items():
        for column, cell in _expand(key, value):
            out[column] = cell
    return out


def _tabulate(records: list[dict]) -> list[list[Any]]:
    flat = [_flatten(record) for record in records[:MAX_ROWS]]
    headers: list[str] = []
    for record in flat:
        for key in record:
            if key not in headers:
                headers.append(key)
    return [headers] + [[record.get(h) for h in headers] for record in flat]


def _scalar(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return json.dumps(value, separators=(",", ":"))


def _collect(data: Any) -> dict[str, list[list[Any]]]:
    sheets: dict[str, list[list[Any]]] = {}

    if isinstance(data, list):
        if data and all(isinstance(i, dict) for i in data):
            sheets["data"] = _tabulate(data)
        else:
            sheets["data"] = [["value"]] + [[_scalar(i)] for i in data[:MAX_ROWS]]
        return sheets

    if isinstance(data, dict):
        scalars: list[list[Any]] = [["key", "value"]]
        extra: dict[str, list[list[Any]]] = {}
        for key, value in data.items():
            if isinstance(value, list) and value and all(isinstance(i, dict) for i in value):
                sheets[key] = _tabulate(value)
            elif isinstance(value, list) and value and not _is_point(value):
                # A list of scalars -- drawing notes, a list of marks. Indexed
                # so a row can be cited by its position in the source file.
                extra[key] = [["index", "value"]] + [
                    [index, _scalar(item)] for index, item in enumerate(value[:MAX_ROWS], start=1)
                ]
                scalars.append([key, _scalar(value)])
            elif isinstance(value, dict):
                for sub_key, sub_value in value.items():
                    for column, cell in _expand(sub_key, sub_value):
                        scalars.append([f"{key}.{column}", cell])
                if key != META_SHEET and value:
                    extra[key] = _tabulate([value])
            else:
                for column, cell in _expand(key, value):
                    scalars.append([column, cell])
        if len(scalars) > 1:
            sheets[META_SHEET] = scalars
        sheets.update(extra)
        return sheets

    return {"data": [["value"], [_scalar(data)]]}


class JsonReader:
    format = "json"
    suffixes = (".json",)

    def sheet_names(self, path: str) -> list[str]:
        return list(_collect(_load(path)))

    def rows(self, path: str, sheet: str | None = None) -> list[list[Any]]:
        sheets = _collect(_load(path))
        if sheet is None:
            sheet = next(iter(sheets))
        if sheet not in sheets:
            raise InputValidationError(
                f"Sheet {sheet!r} not found in JSON.",
                details={"path": str(path), "sheets": list(sheets)},
            )
        return sheets[sheet]

    def inspect(self, path: str) -> FileInspection:
        file = Path(path)
        sheets = _collect(_load(path))
        return FileInspection(
            path=str(file),
            format="json",
            size_bytes=file.stat().st_size,
            # Keys are always row 1 in a table this reader builds.
            sheets=[
                build_sheet_inspection(name, rows, header_hint=1)
                for name, rows in sheets.items()
            ],
            notes=[
                "Arrays of objects and named nested objects each become a record "
                f"sheet. The '{META_SHEET}' key/value sheet lists every individual "
                "property, dotted by its parent object.",
                "A position given as a short numeric array is split into "
                f"{', '.join('_' + axis for axis in AXES)} columns, so read it as "
                "separate numeric fields rather than as text.",
                "A list of plain values becomes a sheet of index and value rows.",
            ],
        )
