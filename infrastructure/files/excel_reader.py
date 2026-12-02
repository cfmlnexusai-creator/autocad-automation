"""Excel reader. Inspects any workbook; assumes no particular schema."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from domain.exceptions import InputValidationError
from domain.models import FileInspection
from infrastructure.files.base import build_sheet_inspection
from infrastructure.logging.setup import get_logger

log = get_logger("files.excel")

MAX_ROWS = 20_000
MAX_COLS = 64


class ExcelReader:
    format = "xlsx"
    suffixes = (".xlsx", ".xlsm")

    def _load(self, path: str, read_only: bool = True):
        try:
            return load_workbook(Path(path), data_only=True, read_only=read_only)
        except Exception as exc:
            raise InputValidationError(
                f"Could not open workbook: {exc}", details={"path": str(path)}
            ) from exc

    def sheet_names(self, path: str) -> list[str]:
        wb = self._load(path)
        try:
            return list(wb.sheetnames)
        finally:
            wb.close()

    def rows(self, path: str, sheet: str | None = None) -> list[list[Any]]:
        wb = self._load(path)
        try:
            ws = wb[sheet] if sheet else wb.worksheets[0]
            out: list[list[Any]] = []
            for index, row in enumerate(ws.iter_rows(values_only=True)):
                if index >= MAX_ROWS:
                    log.warning("%s: truncated at %d rows", Path(path).name, MAX_ROWS)
                    break
                out.append(list(row[:MAX_COLS]))
            while out and all(c is None for c in out[-1]):
                out.pop()
            return out
        except KeyError as exc:
            raise InputValidationError(
                f"Sheet {sheet!r} not found.",
                details={"path": str(path), "sheets": list(wb.sheetnames)},
            ) from exc
        finally:
            wb.close()

    def _merged(self, path: str, sheet: str) -> list[str]:
        """Merged ranges need a non-read-only load, so this is done separately."""
        try:
            wb = self._load(path, read_only=False)
        except InputValidationError:
            return []
        try:
            ws = wb[sheet]
            return [str(r) for r in list(ws.merged_cells.ranges)[:50]]
        except Exception:
            return []
        finally:
            wb.close()

    def inspect(self, path: str) -> FileInspection:
        file = Path(path)
        sheets = []
        for name in self.sheet_names(path):
            rows = self.rows(path, name)
            sheets.append(build_sheet_inspection(name, rows, self._merged(path, name)))
        return FileInspection(
            path=str(file),
            format="xlsx",
            size_bytes=file.stat().st_size,
            sheets=sheets,
            notes=[f"{len(sheets)} sheet(s)"],
        )
