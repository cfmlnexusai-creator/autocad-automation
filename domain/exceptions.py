"""Centralized application errors.

Every failure that crosses a layer boundary is one of these, so a developer can
tell which layer failed from the error type alone (see architecture section 8.3).
"""

from __future__ import annotations


class CadAutomationError(Exception):
    """Base class for every error raised by this application."""

    code = "CAD_AUTOMATION_ERROR"
    layer = "unknown"

    def __init__(self, message: str, *, details: dict | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "layer": self.layer,
            "message": self.message,
            "details": self.details,
        }


class InputValidationError(CadAutomationError):
    code = "INPUT_VALIDATION_ERROR"
    layer = "infrastructure.file_processors"


class AIPlanningError(CadAutomationError):
    code = "AI_PLANNING_ERROR"
    layer = "infrastructure.ai"


class DrawingValidationError(CadAutomationError):
    code = "DRAWING_VALIDATION_ERROR"
    layer = "domain.validators"


class AutoCADConnectionError(CadAutomationError):
    code = "AUTOCAD_CONNECTION_ERROR"
    layer = "infrastructure.autocad"


class AutoCADBusyError(CadAutomationError):
    code = "AUTOCAD_BUSY_ERROR"
    layer = "infrastructure.autocad"


class AutoLISPExecutionError(CadAutomationError):
    code = "AUTOLISP_EXECUTION_ERROR"
    layer = "autolisp"


class DrawingSaveError(CadAutomationError):
    code = "DRAWING_SAVE_ERROR"
    layer = "infrastructure.autocad"


class ExecutionTimeoutError(CadAutomationError):
    code = "EXECUTION_TIMEOUT_ERROR"
    layer = "infrastructure.autocad"


class ApprovalRejectedError(CadAutomationError):
    code = "APPROVAL_REJECTED"
    layer = "interfaces"


class AIUnavailableError(CadAutomationError):
    """OpenAI is required for this workflow and is not usable."""

    code = "AI_UNAVAILABLE"
    layer = "infrastructure.ai"


class AIPlanIncompleteError(CadAutomationError):
    """The AI asked for clarification instead of producing an executable plan."""

    code = "AI_PLAN_INCOMPLETE"
    layer = "infrastructure.ai"


class ToolOrchestrationError(CadAutomationError):
    """The bounded planning loop hit a limit or a tool failed irrecoverably."""

    code = "TOOL_ORCHESTRATION_ERROR"
    layer = "infrastructure.ai"


class McpClientError(CadAutomationError):
    code = "MCP_CLIENT_ERROR"
    layer = "infrastructure.mcp"


class DatasetError(CadAutomationError):
    """A plan referenced a normalised dataset that is missing or malformed."""

    code = "DATASET_ERROR"
    layer = "application"


class PlanExpansionError(CadAutomationError):
    code = "PLAN_EXPANSION_ERROR"
    layer = "application"


class DrawingVerificationError(CadAutomationError):
    code = "DRAWING_VERIFICATION_ERROR"
    layer = "infrastructure.autocad"


class SecurityConfigurationError(CadAutomationError):
    """AutoCAD security settings block execution and must not be changed silently."""

    code = "SECURITY_CONFIGURATION_ERROR"
    layer = "infrastructure.autocad"


class UncertainCompletionError(CadAutomationError):
    """A CAD mutation was started and its completion could not be confirmed.

    Never retried automatically: repeating a command that may already have run
    would duplicate entities in the drawing.
    """

    code = "UNCERTAIN_COMPLETION"
    layer = "infrastructure.autocad"
