"""Input inspection tools.

All read-only. These let the AI understand an unfamiliar file structure
without the whole workbook being pushed through the model.
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from pydantic import Field

from application.services.dataset_service import DatasetStore
from config.settings import Settings
from domain.exceptions import CadAutomationError
from domain.models import FieldMapping
from domain.transformations import Transformation, transform_dataset
from domain.validators import validate_dataset, validate_input_file
from infrastructure.files import normalize, reader_for, supported_suffixes
from infrastructure.files.base import jsonable_rows
from infrastructure.logging.setup import get_logger

log = get_logger("mcp.inspection")

MAX_RANGE_ROWS = 200
MAX_RANGE_COLS = 40


def _fail(exc: CadAutomationError) -> dict[str, Any]:
    return {"ok": False, "error": exc.to_dict()}


def register(mcp) -> None:
    @mcp.tool()
    def transform_normalized_data(
        job_id: str, source: str, name: str,
        steps: Annotated[list[Transformation], Field(min_length=1, max_length=12)],
    ) -> dict[str, Any]:
        """Save a derived dataset using registered transforms and retained source row IDs.

        Group sorts equal keys together. Distinct retains the first matching row.
        Index and grid fields are presentation coordinates or labels. Cast
        re-reads a field as a number or as text: use it after filtering a
        key/value sheet down to its numeric rows, so a dimension stored in a
        mixed column can be used as a number. A value that cannot be read is an
        error naming the row, never a default.

        Transform only what the request asks for: sorting or filtering a
        schedule nobody asked to reorder changes the client's data.
        """
        store = DatasetStore(Settings.load().outputs_dir)
        try:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id) or not re.fullmatch(
                r"[a-z][a-z0-9_]{0,30}", source
            ):
                raise ValueError("Invalid job ID or source dataset name.")
            if name in store.names(job_id):
                raise ValueError("Choose a new dataset name for the derived dataset.")
            dataset = transform_dataset(store.load(job_id, source), name, steps)
            validation = validate_dataset(dataset)
            if validation.passed:
                store.save(job_id, dataset)
            return {"ok": validation.passed, "dataset": dataset.summary(),
                    "issues": [issue.model_dump() for issue in validation.issues[:10]]}
        except CadAutomationError as exc:
            return _fail(exc)
        except (ValueError, TypeError, OverflowError) as exc:
            return {"ok": False, "error": {"code": "INVALID_DATA_TRANSFORM",
                                           "message": str(exc)}}

    @mcp.tool()
    def list_input_files() -> dict[str, Any]:
        """List the input files available to draw from, with sizes and formats.

        Use this when the user refers to a file without giving a full path.
        """
        settings = Settings.load()
        files = []
        for path in sorted(settings.inputs_dir.glob("*")):
            if path.is_file() and path.suffix.lower() in supported_suffixes():
                files.append(
                    {
                        "path": str(path),
                        "name": path.name,
                        "format": path.suffix.lower().lstrip("."),
                        "size_bytes": path.stat().st_size,
                    }
                )
        return {"ok": True, "inputs_dir": str(settings.inputs_dir), "files": files}

    @mcp.tool()
    def inspect_workbook(path: str) -> dict[str, Any]:
        """Describe a whole input file: sheets, sizes, header rows and unit hints.

        Works for registered spreadsheet, CAD, image and document readers. Call this first for any file you have
        not seen. It does not read every row -- use inspect_sheet and
        read_sheet_range for detail.

        Args:
            path: Path to the input file.
        """
        try:
            validate_input_file(path)
            inspection = reader_for(path).inspect(path)
        except CadAutomationError as exc:
            return _fail(exc)
        return {
            "ok": True,
            "path": inspection.path,
            "format": inspection.format,
            "size_bytes": inspection.size_bytes,
            "notes": inspection.notes,
            "sheets": [
                {
                    "name": s.name,
                    "rows": s.rows,
                    "columns": s.columns,
                    "header_row": s.header_row,
                    "header_candidates": s.header_candidates,
                    "unit_hints": s.unit_hints,
                    "merged_cells": s.merged_cells[:10],
                }
                for s in inspection.sheets
            ],
        }

    @mcp.tool()
    def inspect_sheet(path: str, sheet: str) -> dict[str, Any]:
        """Describe one sheet in detail: header row, metadata above it, and a
        profile of every column (header, type, value range, sample values).

        This is normally enough to decide what each column means. Nothing is
        assumed about the client's naming.

        Args:
            path: Path to the input file.
            sheet: Sheet name, from inspect_workbook.
        """
        try:
            validate_input_file(path)
            inspection = reader_for(path).inspect(path)
        except CadAutomationError as exc:
            return _fail(exc)

        for s in inspection.sheets:
            if s.name == sheet:
                return {"ok": True, "sheet": s.model_dump()}
        return {
            "ok": False,
            "error": {
                "code": "SHEET_NOT_FOUND",
                "layer": "interfaces.mcp",
                "message": f"Sheet {sheet!r} not found.",
                "details": {"available": [s.name for s in inspection.sheets]},
            },
        }

    @mcp.tool()
    def read_sheet_range(
        path: str, sheet: str, start_row: int = 1, end_row: int = 20, max_columns: int = 20
    ) -> dict[str, Any]:
        """Read raw cell values from a row range (1-based, inclusive).

        Use sparingly and on small ranges: this is for resolving ambiguity, not
        for loading the data. Extraction is done by get_normalized_data.

        Args:
            path: Path to the input file.
            sheet: Sheet name.
            start_row: First row to read, 1-based.
            end_row: Last row to read, 1-based and inclusive.
            max_columns: Maximum number of columns to return per row.
        """
        try:
            validate_input_file(path)
            rows = reader_for(path).rows(path, sheet)
        except CadAutomationError as exc:
            return _fail(exc)

        start = max(1, int(start_row))
        end = min(int(end_row), start + MAX_RANGE_ROWS - 1, len(rows))
        columns = min(int(max_columns), MAX_RANGE_COLS)
        window = jsonable_rows(rows[start - 1 : end])
        return {
            "ok": True,
            "sheet": sheet,
            "start_row": start,
            "end_row": end,
            "total_rows": len(rows),
            "truncated": end < len(rows),
            "rows": [r[:columns] for r in window],
        }

    @mcp.tool()
    def get_normalized_data(
        job_id: str,
        name: str,
        path: str,
        sheet: str,
        header_row: int,
        fields: list[FieldMapping],
        units: str = "mm",
        max_rows: int | None = None,
    ) -> dict[str, Any]:
        """Extract a named dataset. Each mapping requires field and the exact source_header
        (or source_column_index). Use kind="text" for identifiers with leading zeros.

        This is how unfamiliar files become usable: you decide which source
        column means what, and Python reads the values deterministically. The
        model's numbers are never used -- only its mapping. Every record keeps
        its source row.

        Drawing operations ending in `_from_data` refer to the dataset by name,
        so one operation can draw hundreds of entities from the client's values.

        Args:
            job_id: The current job id, given to you in the task description.
            name: Short lowercase dataset name, e.g. "columns" or "holes".
            path: Path to the input file.
            sheet: Sheet name.
            header_row: 1-based row index of the header row.
            fields: Column mapping, one entry per normalised field. Mark
                tag/mark columns with role "identifier" so duplicates are
                caught. Rows whose mapped values cannot be read are reported,
                never guessed at.
            units: Units of the extracted numbers after scaling.
            max_rows: Optional cap on the number of records.
        """
        settings = Settings.load()
        try:
            validate_input_file(path)
            mappings = [FieldMapping.model_validate(f) for f in fields]
            rows = reader_for(path).rows(path, sheet)
            dataset = normalize(
                name=name,
                source_file=str(path),
                sheet=sheet,
                rows=rows,
                header_row=int(header_row),
                fields=mappings,
                units=units,  # type: ignore[arg-type]
                max_rows=max_rows,
            )
        except CadAutomationError as exc:
            return _fail(exc)
        except Exception as exc:
            return {
                "ok": False,
                "error": {
                    "code": "FIELD_MAPPING_INVALID",
                    "layer": "interfaces.mcp",
                    "message": str(exc),
                    "details": {"fields": fields},
                },
            }

        report = validate_dataset(dataset)
        store = DatasetStore(settings.outputs_dir)
        store.save(job_id, dataset)

        return {
            "ok": report.passed,
            "dataset": dataset.summary(sample=3),
            "validation": {
                "passed": report.passed,
                "issues": [i.model_dump() for i in report.issues[:20]],
            },
        }
