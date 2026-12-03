"""Picks a reader by file extension. Adding a format means adding a reader."""

from __future__ import annotations

from pathlib import Path

from domain.exceptions import InputValidationError
from infrastructure.files.csv_reader import CsvReader
from infrastructure.files.excel_reader import ExcelReader
from infrastructure.files.json_reader import JsonReader

from infrastructure.files.text_reader import TextReader

from infrastructure.files.document_readers import DwgReader, DxfReader, LegacyExcelReader, PdfReader, RasterReader, WordReader

READERS = (ExcelReader(), CsvReader(), JsonReader(), TextReader(), WordReader(), LegacyExcelReader(),
           PdfReader(), DxfReader(), DwgReader(), RasterReader())
def reader_for(path: str | Path):
    suffix = Path(path).suffix.lower()
    for reader in READERS:
        if suffix in reader.suffixes:
            return reader
    raise InputValidationError(
        f"No reader for {suffix!r}.",
        details={
            "path": str(path),
            "supported": sorted({s for r in READERS for s in r.suffixes}),
        },
    )


def supported_suffixes() -> list[str]:
    return sorted({s for r in READERS for s in r.suffixes})
