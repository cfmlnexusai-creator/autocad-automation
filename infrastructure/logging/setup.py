"""Structured, job-scoped logging. One log file per job, plus console output."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

_JOB_ID = "-"


class _JobFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.job_id = getattr(record, "job_id", _JOB_ID)
        return True


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "job_id": getattr(record, "job_id", "-"),
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        extra = getattr(record, "data", None)
        if extra:
            payload["data"] = extra
        return json.dumps(payload, default=str)


def configure(logs_dir: Path, job_id: str, level: str = "INFO") -> logging.Logger:
    """Attach a console handler (human) and a file handler (JSON) for this job."""
    global _JOB_ID
    _JOB_ID = job_id

    logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("autocad_ai")
    root.setLevel(level.upper())
    root.handlers.clear()
    root.propagate = False

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter("%(levelname)-7s %(name)-28s %(message)s"))
    console.addFilter(_JobFilter())
    root.addHandler(console)

    file_handler = logging.FileHandler(logs_dir / f"{job_id}.log", encoding="utf-8")
    file_handler.setFormatter(_JsonFormatter())
    file_handler.addFilter(_JobFilter())
    root.addHandler(file_handler)

    return root


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"autocad_ai.{name}")
