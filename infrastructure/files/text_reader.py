"""Expose UTF-8 drafting notes with stable source line numbers."""
from pathlib import Path

from domain.exceptions import InputValidationError
from domain.models import FileInspection
from infrastructure.files.base import build_sheet_inspection


class TextReader:
    format = "txt"
    suffixes = (".txt",)

    def sheet_names(self, path):
        return ["notes"]

    def rows(self, path, sheet=None):
        if sheet not in (None, "notes"):
            raise InputValidationError(f"Unknown text sheet {sheet!r}. Use notes.")
        try:
            with Path(path).open("r", encoding="utf-8-sig") as stream:
                lines = stream.read(1_000_001)
        except (OSError, UnicodeError) as exc:
            raise InputValidationError(f"Cannot read {path} as UTF-8 text: {exc}") from exc
        if len(lines) > 1_000_000:
            raise InputValidationError("Split drafting notes into files under one million characters.")
        return [["source_line", "text"], *[
            [number, line] for number, line in enumerate(lines.splitlines(), 1) if line.strip()
        ]]

    def inspect(self, path):
        return FileInspection(path=str(path), format=self.format, size_bytes=Path(path).stat().st_size,
                              sheets=[build_sheet_inspection("notes", self.rows(path))])
