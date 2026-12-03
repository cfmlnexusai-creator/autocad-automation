"""JSON reader.

Arrays of objects become record sheets. Named flat objects also get a
one-record sheet so fields describing a single item can be used together.
The key/value metadata sheet preserves the original scalar lookup behavior.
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


def _load(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InputValidationError(
            f"Could not read JSON: {exc}", details={"path": str(path)}
        ) from exc


def _tabulate(records: list[dict]) -> list[list[Any]]:
    headers: list[str] = []
    for record in records:
        for key in record:
            if key not in headers:
                headers.append(key)
    rows: list[list[Any]] = [headers]
    for record in records[:MAX_ROWS]:
        rows.append([_scalar(record.get(h)) for h in headers])
    return rows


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
        singletons: dict[str, list[list[Any]]] = {}
        for key, value in data.items():
            if isinstance(value, list) and value and all(isinstance(i, dict) for i in value):
                sheets[key] = _tabulate(value)
            elif isinstance(value, dict):
                for sub_key, sub_value in value.items():
                    scalars.append([f"{key}.{sub_key}", _scalar(sub_value)])
                if key != META_SHEET and value and not any(
                    isinstance(cell, (dict, list)) for cell in value.values()
                ):
                    singletons[key] = _tabulate([value])
            else:
                scalars.append([key, _scalar(value)])
        if len(scalars) > 1:
            sheets[META_SHEET] = scalars
        sheets.update(singletons)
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
                "Arrays and named flat objects become record sheets. "
                f"The '{META_SHEET}' key/value sheet lists individual properties."
            ],
        )
