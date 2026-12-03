"""Composition root.

The only place that decides which adapter implements which port. Nothing in
domain/ or application/ imports this module.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass

from application.services.dataset_service import DatasetStore
from application.services.execution_service import ExecutionService
from application.services.plan_service import PlanService
from application.workflows.drawing_workflow import DrawingWorkflow
from config.settings import Settings
from domain.exceptions import AIUnavailableError
from infrastructure.ai.drawing_planner import DrawingPlanner
from infrastructure.ai.openai_client import OpenAIClient
from infrastructure.logging.setup import get_logger
from infrastructure.mcp.client import McpStdioClient

log = get_logger("container")


@dataclass
class Container:
    settings: Settings
    plans: PlanService
    execution: ExecutionService
    datasets: DatasetStore


def build(settings: Settings | None = None) -> Container:
    """Services that need neither the AI nor MCP: validation, execution, replay."""
    settings = settings or Settings.load()
    return Container(
        settings=settings,
        plans=PlanService(settings),
        execution=ExecutionService(settings),
        datasets=DatasetStore(settings.outputs_dir),
    )


def build_openai_client(settings: Settings) -> OpenAIClient:
    if not settings.has_openai:
        raise AIUnavailableError(
            "No OpenAI API key is configured. Planning a drawing from a prompt "
            "requires the AI. Set OPENAI_API_KEY in .env, or replay an existing "
            "approved plan with 'python main.py execute --plan <file>'."
        )
    return OpenAIClient(
        api_key=settings.openai_api_key,
        model=settings.openai_model,
        timeout=settings.openai_timeout_s,
        base_url=settings.openai_base_url,
    )


@contextmanager
def planning_session(settings: Settings | None = None):
    """A workflow with the AI planner and a live MCP session.

    The MCP server runs as a child process over stdio for the duration of the
    planning session and is shut down afterwards.
    """
    settings = settings or Settings.load()
    client = build_openai_client(settings)

    mcp = McpStdioClient(
        startup_timeout_s=settings.mcp_startup_timeout_s,
        env={"AUTOCAD_MCP_JOB_ROOT": str(settings.outputs_dir.resolve())},
    )
    mcp.start()
    try:
        planner = DrawingPlanner(settings=settings, client=client, mcp=mcp)
        yield DrawingWorkflow(settings=settings, planner=planner), mcp
    finally:
        mcp.stop()
