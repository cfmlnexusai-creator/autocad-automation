"""Picks a reader by file extension. Adding a format means adding a reader."""

from __future__ import annotations

from pathlib import Path

from domain.exceptions import InputValidationError
from infrastructure.files.csv_reader import CsvReader
from infrastructure.files.excel_reader import ExcelReader
from infrastructure.files.json_reader import JsonReader

READERS = (ExcelReader(), CsvReader(), JsonReader())

#: Formats planned but not implemented in this POC. Named so that a request for
#: one fails clearly instead of looking unsupported for no reason.
PLANNED_FORMATS = {
    ".pdf": "PDF extraction is planned, not implemented in this POC.",
    ".png": "Image input is planned, not implemented in this POC.",
    ".jpg": "Image input is planned, not implemented in this POC.",
    ".dwg": "Reading existing DWG input is planned, not implemented in this POC.",
}


def reader_for(path: str | Path):
    suffix = Path(path).suffix.lower()
    for reader in READERS:
        if suffix in reader.suffixes:
            return reader
    if suffix in PLANNED_FORMATS:
        raise InputValidationError(
            PLANNED_FORMATS[suffix], details={"path": str(path), "format": suffix}
        )
    raise InputValidationError(
        f"No reader for {suffix!r}.",
        details={
            "path": str(path),
            "supported": sorted({s for r in READERS for s in r.suffixes}),
        },
    )


def supported_suffixes() -> list[str]:
    return sorted({s for r in READERS for s in r.suffixes})
