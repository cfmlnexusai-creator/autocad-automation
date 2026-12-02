"""Ports. The application layer depends only on these, never on adapters."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from domain.models import (
    DrawingPlan,
    ExecutionProgram,
    FileInspection,
    NormalizedDataset,
    PlanDraft,
)


@runtime_checkable
class InputFileReader(Protocol):
    """Inspects a client file without assuming any schema."""

    format: str
    suffixes: tuple[str, ...]

    def inspect(self, path: str) -> FileInspection: ...

    def sheet_names(self, path: str) -> list[str]: ...

    def rows(self, path: str, sheet: str | None = None) -> list[list[Any]]: ...


@runtime_checkable
class DrawingPlanner(Protocol):
    """Produces a drawing plan from a prompt and input files."""

    mode: str
    model: str | None

    def plan(
        self,
        job_id: str,
        prompt: str,
        input_files: list[str],
        clarifications: list[tuple[str, str]] | None = None,
    ) -> tuple[PlanDraft, dict[str, Any]]: ...


@runtime_checkable
class CadPort(Protocol):
    """Executes a program of CAD primitives."""

    name: str

    def execute(
        self,
        program: ExecutionProgram,
        job_dir: str,
        dwg_name: str,
        template: str | None = None,
    ) -> Any: ...


@runtime_checkable
class DatasetRepository(Protocol):
    def save(self, job_id: str, dataset: NormalizedDataset): ...

    def load(self, job_id: str, name: str) -> NormalizedDataset: ...

    def load_all(self, job_id: str, names: list[str] | None = None) -> dict[str, NormalizedDataset]: ...


@runtime_checkable
class PlanRepository(Protocol):
    def save(self, plan: DrawingPlan): ...

    def load(self, path: str) -> DrawingPlan: ...
