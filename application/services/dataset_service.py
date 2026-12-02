"""Job-scoped store for normalised datasets.

Datasets are written to the job directory by whichever process produced them
(the MCP server runs separately from the CLI), and read back at execution time.
Putting them on disk keeps the two processes decoupled and makes every drawing
replayable from its job folder alone.
"""

from __future__ import annotations

from pathlib import Path

from domain.exceptions import DatasetError
from domain.models import NormalizedDataset
from infrastructure.logging.setup import get_logger

log = get_logger("dataset_store")

DATASETS_DIRNAME = "datasets"


class DatasetStore:
    def __init__(self, outputs_dir: Path) -> None:
        self.outputs_dir = Path(outputs_dir)

    def _dir(self, job_id: str) -> Path:
        path = self.outputs_dir / job_id / DATASETS_DIRNAME
        path.mkdir(parents=True, exist_ok=True)
        return path

    def save(self, job_id: str, dataset: NormalizedDataset) -> Path:
        path = self._dir(job_id) / f"{dataset.name}.json"
        path.write_text(dataset.model_dump_json(indent=2), encoding="utf-8")
        log.info("saved dataset %s (%d records)", dataset.name, len(dataset.records))
        return path

    def load(self, job_id: str, name: str) -> NormalizedDataset:
        path = self._dir(job_id) / f"{name}.json"
        if not path.is_file():
            raise DatasetError(
                f"Dataset {name!r} was not found for job {job_id}.",
                details={"expected_path": str(path), "available": self.names(job_id)},
            )
        try:
            return NormalizedDataset.model_validate_json(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise DatasetError(
                f"Dataset {name!r} is unreadable: {exc}", details={"path": str(path)}
            ) from exc

    def names(self, job_id: str) -> list[str]:
        directory = self.outputs_dir / job_id / DATASETS_DIRNAME
        if not directory.is_dir():
            return []
        return sorted(p.stem for p in directory.glob("*.json"))

    def load_all(self, job_id: str, names: list[str] | None = None) -> dict[str, NormalizedDataset]:
        wanted = names if names is not None else self.names(job_id)
        return {name: self.load(job_id, name) for name in wanted}

    def summaries(self, job_id: str) -> list[dict]:
        return [self.load(job_id, name).summary() for name in self.names(job_id)]
