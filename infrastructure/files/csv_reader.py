"""CSV reader. Presented as a single sheet named "data"."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

from domain.exceptions import InputValidationError
from domain.models import FileInspection
from infrastructure.files.base import build_sheet_inspection

MAX_ROWS = 20_000
SHEET = "data"


class CsvReader:
    format = "csv"
    suffixes = (".csv",)

    def sheet_names(self, path: str) -> list[str]:
        return [SHEET]

    def rows(self, path: str, sheet: str | None = None) -> list[list[Any]]:
        file = Path(path)
        try:
            text = file.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            text = file.read_text(encoding="latin-1")
        except OSError as exc:
            raise InputValidationError(
                f"Could not read CSV: {exc}", details={"path": str(file)}
            ) from exc

        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel

        out: list[list[Any]] = []
        for index, row in enumerate(csv.reader(text.splitlines(), dialect)):
            if index >= MAX_ROWS:
                break
            out.append(list(row))
        return out

    def inspect(self, path: str) -> FileInspection:
        file = Path(path)
        rows = self.rows(path)
        return FileInspection(
            path=str(file),
            format="csv",
            size_bytes=file.stat().st_size,
            sheets=[build_sheet_inspection(SHEET, rows)],
            notes=["CSV is presented as a single sheet named 'data'"],
        )
