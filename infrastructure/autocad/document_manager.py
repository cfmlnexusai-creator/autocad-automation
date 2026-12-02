"""Working-document lifecycle.

Explicit document identity throughout: the adapter always knows which document
it created and only ever touches that one. Client drawings are never opened,
and an output file is never overwritten.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from domain.exceptions import AutoLISPExecutionError
from infrastructure.autocad.connection import AutoCadConnection
from infrastructure.logging.setup import get_logger

log = get_logger("autocad.documents")


def unique_path(path: Path) -> Path:
    """Never overwrite an existing drawing."""
    if not path.exists():
        return path
    for n in range(2, 1000):
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        if not candidate.exists():
            log.warning("%s already exists, writing %s instead", path.name, candidate.name)
            return candidate
    raise AutoLISPExecutionError(
        "Could not find a free output file name.", details={"path": str(path)}
    )


@dataclass
class WorkingDocument:
    document: Any
    name: str
    saved_path: str | None = None


class DocumentManager:
    def __init__(self, connection: AutoCadConnection) -> None:
        self.connection = connection

    def open_working_document(self, template: str | None = None) -> WorkingDocument:
        doc = self.connection.new_document(template)
        name = self.connection.document_name(doc)
        return WorkingDocument(document=doc, name=name)

    def save(self, working: WorkingDocument, target: Path) -> str:
        path = unique_path(target)
        working.saved_path = self.connection.save_as(working.document, path)
        return working.saved_path

    def close(self, working: WorkingDocument) -> None:
        """Only ever called for a document this manager created, after a save."""
        if working.saved_path is None:
            log.warning("refusing to close %s: it has not been saved", working.name)
            return
        self.connection.close_document(working.document)
