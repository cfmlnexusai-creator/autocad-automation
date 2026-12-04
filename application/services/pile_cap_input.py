"""Prepare a source-bound pile-cap input for planning and replay."""
from __future__ import annotations

import json
import hashlib
from pathlib import Path

from application.services.dataset_service import DatasetStore
from domain.exceptions import InputValidationError
from domain.models import FieldMapping, NormalizedDataset
from domain.pile_cap_detail import PileCapDetailInput, compile_pile_cap_detail

DATASET = "pile_cap_detail"
FORMAT = "pile-cap-detail/1"


def prepare_pile_cap_input(job_id: str, paths: list[str], store: DatasetStore) -> None:
    for path in map(Path, paths):
        if path.suffix.lower() != ".json":
            continue
        try:
            raw = path.read_bytes()
            data = json.loads(raw.decode("utf-8-sig"))
        except (OSError, ValueError):
            continue  # General JSON inspection reports its own input errors.
        if not isinstance(data, dict) or data.get("format") not in (FORMAT, "pile-cap-view/1"):
            continue
        if len(paths) != 1:
            raise InputValidationError("Supply the one complete pile-cap detail specification.")
        try:
            source = PileCapDetailInput.model_validate(data)
            compile_pile_cap_detail(source)
        except ValueError as exc:
            raise InputValidationError(f"Pile-cap detail source is incomplete: {exc}") from exc
        row = {"source_row": 1, "specification": source.model_dump_json(),
               "sha256": hashlib.sha256(raw).hexdigest()}
        store.save(job_id, NormalizedDataset(
            name=DATASET, sheet=source.format, source_file=str(path.resolve()), header_row=1,
            fields=[FieldMapping(field=key, source_header=key, kind="text")
                    for key in ("specification", "sha256")],
            records=[row], raw_records=[row],
        ))
