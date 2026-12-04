"""Single source of runtime configuration. Read from environment / .env."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent.parent

def _prompt_version() -> str:
    """The runtime prompt version, read from the prompt itself.

    Kept as a lookup rather than a literal: this read "planner-v2" while the
    prompt in use was planner-v12, so the environment check reported a version
    nothing had used for ten revisions. A trace that records the wrong prompt
    version cannot explain a behaviour change.
    """
    from infrastructure.ai.prompts import PROMPT_VERSION

    return PROMPT_VERSION


#: Versions stamped into every plan and execution report.
VERSIONS = {
    "app": "0.2.0-poc",
    "plan_schema": "2.0",
    "result_schema": "2.0",
    "mcp_contract": "2.0",
    "tool_schema": "2.0",
    "autolisp_library": "0.2.0",
    "prompt": _prompt_version(),
    "standards": "1.0",
}

#: USD per 1M tokens, used only for the cost estimate in the execution report.
MODEL_PRICING = {
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
}
DEFAULT_PRICING = (0.50, 1.50)

#: Cached input tokens are billed at a fraction of the input rate. An estimate
#: for reporting, not a billing authority.
CACHED_INPUT_MULTIPLIER = 0.25


@dataclass
class Settings:
    root: Path = ROOT
    inputs_dir: Path = field(default_factory=lambda: ROOT / "inputs")
    outputs_dir: Path = field(default_factory=lambda: ROOT / "outputs")
    logs_dir: Path = field(default_factory=lambda: ROOT / "logs")
    autolisp_dir: Path = field(default_factory=lambda: ROOT / "autolisp")
    config_dir: Path = field(default_factory=lambda: ROOT / "config")

    # --- AI ---------------------------------------------------------------- #
    openai_api_key: str | None = None
    openai_model: str = "gpt-4.1-mini"
    openai_base_url: str | None = None
    openai_timeout_s: float = 120.0
    #: Bounds on the planning loop, so a confused model cannot spend forever.
    # A complex drawing is the product objective, and a complex source file has
    # a sheet per component: a bearing plate with eight component sheets and
    # nine requirements reached its submission with one call left, three live
    # runs in a row, and got the bolt circle wrong each time. Raised for the
    # drawings this is actually for; MAX_TOOL_CALLS still caps it.
    max_tool_calls: int = 40
    max_planning_rounds: int = 3
    max_clarification_turns: int = 3
    #: How many times the planner may be asked to complete an incomplete plan.
    max_requirement_corrections: int = 2
    #: Hard ceiling on correction rounds. Rounds beyond
    #: max_requirement_corrections are granted only while each one strictly
    #: improves the requirement report.
    max_correction_ceiling: int = 5
    #: Run the labelled AI-assisted pass over requirements arithmetic cannot settle.
    semantic_requirement_review: bool = True

    # --- MCP ---------------------------------------------------------------- #
    mcp_enabled: bool = True
    mcp_startup_timeout_s: float = 60.0

    # --- AutoCAD ------------------------------------------------------------ #
    autocad_progid: str = "AutoCAD.Application"
    autocad_visible: bool = True
    autocad_template: str | None = None
    execution_timeout_s: float = 300.0
    poll_interval_s: float = 0.25
    autolisp_reload: bool = False
    autocad_close_after_save: bool = True
    #: Never true unless the user explicitly authorises it. Changing AutoCAD's
    #: trusted paths is a security setting on the user's machine.
    autocad_allow_trusted_path_change: bool = False
    #: Geometry comparison tolerance when verifying what AutoCAD created.
    geometry_tolerance_mm: float = 0.001
    #: How long to wait for another process to release the AutoCAD lock.
    lock_timeout_s: float = 300.0
    cad_lock_root: Path | None = None
    #: Remove the generated driver .lsp once a job finishes.
    cleanup_driver_files: bool = True
    #: An approval older than this must be renewed before it can authorise a job.
    approval_max_age_s: float = 86400.0

    log_level: str = "INFO"

    @classmethod
    def load(cls) -> "Settings":
        """Read configuration, giving the project .env precedence.

        The project .env deliberately outranks the ambient shell environment: an
        unrelated OPENAI_API_KEY left over in a terminal is otherwise impossible
        to diagnose from the provider's 401 alone.
        """
        dotenv_path = ROOT / ".env"
        file_env = (
            {k: v for k, v in dotenv_values(dotenv_path).items() if v}
            if dotenv_path.is_file()
            else {}
        )
        load_dotenv(dotenv_path, override=True)

        # A blank line in .env ("OPENAI_BASE_URL=") becomes an empty string in
        # os.environ, and libraries that read the environment directly cannot
        # tell that apart from a deliberate setting. The OpenAI SDK, for one,
        # takes OPENAI_BASE_URL="" as the base URL and fails every request with
        # a bare "Connection error.". A key left blank means "unset", so unset
        # it rather than letting the empty string travel.
        for name, value in dotenv_values(dotenv_path).items() if dotenv_path.is_file() else ():
            if not (value or "").strip() and not (os.environ.get(name) or "").strip():
                os.environ.pop(name, None)

        def pick(*names: str) -> str | None:
            for source in (file_env, os.environ):
                for name in names:
                    value = source.get(name)
                    if value:
                        return value
            return None

        def flag(name: str, default: str = "0") -> bool:
            return (pick(name) or default).strip().lower() in ("1", "true", "yes", "on")

        s = cls()
        if job_root := os.environ.get("AUTOCAD_MCP_JOB_ROOT"):
            s.outputs_dir = Path(job_root).resolve()
        # OPENAI is accepted as an alias so an existing .env need not be renamed.
        s.openai_api_key = pick("OPENAI_API_KEY", "OPENAI")
        s.openai_model = pick("OPENAI_MODEL") or s.openai_model
        s.openai_base_url = pick("OPENAI_BASE_URL")
        s.openai_timeout_s = float(pick("OPENAI_TIMEOUT_S") or s.openai_timeout_s)
        s.max_tool_calls = int(pick("MAX_TOOL_CALLS") or s.max_tool_calls)
        s.max_planning_rounds = int(pick("MAX_PLANNING_ROUNDS") or s.max_planning_rounds)
        s.max_clarification_turns = int(
            pick("MAX_CLARIFICATION_TURNS") or s.max_clarification_turns
        )

        s.max_requirement_corrections = int(
            pick("MAX_REQUIREMENT_CORRECTIONS") or s.max_requirement_corrections
        )
        s.max_correction_ceiling = int(
            pick("MAX_CORRECTION_CEILING") or s.max_correction_ceiling
        )
        s.semantic_requirement_review = flag("SEMANTIC_REQUIREMENT_REVIEW", "1")

        s.mcp_enabled = flag("MCP_ENABLED", "1")
        s.mcp_startup_timeout_s = float(pick("MCP_STARTUP_TIMEOUT_S") or s.mcp_startup_timeout_s)

        s.autocad_progid = pick("AUTOCAD_PROGID") or s.autocad_progid
        s.autocad_visible = flag("AUTOCAD_VISIBLE", "1")
        s.autocad_template = pick("AUTOCAD_TEMPLATE")
        s.execution_timeout_s = float(pick("EXECUTION_TIMEOUT_S") or s.execution_timeout_s)
        s.autolisp_reload = flag("AUTOLISP_RELOAD", "0")
        s.autocad_close_after_save = flag("AUTOCAD_CLOSE_AFTER_SAVE", "1")
        s.autocad_allow_trusted_path_change = flag("AUTOCAD_ALLOW_TRUSTED_PATH_CHANGE", "0")
        s.geometry_tolerance_mm = float(
            pick("GEOMETRY_TOLERANCE_MM") or s.geometry_tolerance_mm
        )
        s.lock_timeout_s = float(pick("LOCK_TIMEOUT_S") or s.lock_timeout_s)
        s.cleanup_driver_files = flag("CLEANUP_DRIVER_FILES", "1")
        s.approval_max_age_s = float(pick("APPROVAL_MAX_AGE_S") or s.approval_max_age_s)

        s.log_level = pick("LOG_LEVEL") or s.log_level

        for d in (s.inputs_dir, s.outputs_dir, s.logs_dir):
            d.mkdir(parents=True, exist_ok=True)
        return s

    def job_dir(self, job_id: str) -> Path:
        d = self.outputs_dir / job_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def has_openai(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def lisp_run_dir(self) -> Path:
        """Where generated .lsp driver files go.

        Deliberately inside the AutoLISP library folder: that way exactly one
        directory needs to be trusted in AutoCAD, instead of the whole project
        plus every job output folder.
        """
        d = self.autolisp_dir / "_run"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def lock_dir(self) -> Path:
        """Where the cross-process execution lock and in-flight marker live.

        One directory per installation, not per job: the lock protects a single
        AutoCAD instance against every process that might drive it.
        """
        d = (self.cad_lock_root or self.outputs_dir) / "_locks"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def standards(self) -> dict:
        return load_standards(self.config_dir / "drawing_standards.json")

    def price_for(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cached_tokens: int = 0,
    ) -> float:
        """Estimated USD. Cached prompt tokens are billed at a reduced rate."""
        inp, out = MODEL_PRICING.get(model, DEFAULT_PRICING)
        fresh = max(0, prompt_tokens - cached_tokens)
        return round(
            fresh / 1e6 * inp
            + cached_tokens / 1e6 * inp * CACHED_INPUT_MULTIPLIER
            + completion_tokens / 1e6 * out,
            6,
        )


@lru_cache(maxsize=4)
def load_standards(path: Path) -> dict:
    if not Path(path).is_file():
        return {}
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
