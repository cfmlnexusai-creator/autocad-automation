"""The Python <-> AutoLISP bridge.

Python writes s-expressions (AutoLISP reads them natively with ``read``) and
AutoLISP writes JSON (Python reads it natively). One request file carries a
whole execution program, so an N-entity drawing costs one COM round trip.

Nothing here knows what kind of drawing is being produced. It serialises
primitives from the registry and nothing else.
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

from domain.exceptions import AutoLISPExecutionError, ExecutionTimeoutError
from domain.models import ExecutionProgram
from infrastructure.logging.setup import get_logger

log = get_logger("autocad.executor")

#: Parameters that must stay AutoLISP integers.
INTEGER_KEYS = {"color", "op_count"}
#: Hard caps on what may be serialised into a request file.
MAX_STRING_CHARS = 1024
MAX_ABS_VALUE = 1e9

LIBRARY_FILES = (
    "loader.lsp",
    "utilities/coordinates.lsp",
    "utilities/validation.lsp",
    "utilities/error_handler.lsp",
    "utilities/json.lsp",
    "core/layers.lsp",
    "core/entities.lsp",
    "core/annotations.lsp",
    "core/dimensions.lsp",
    "core/hatches.lsp",
    "core/blocks.lsp",
    "core/runner.lsp",
)


def lisp_path(path: Path | str) -> str:
    """AutoLISP string paths use forward slashes."""
    return str(path).replace("\\", "/")


def _lisp_string(value: str) -> str:
    """Escape a string so it survives as exactly one AutoLISP string literal.

    The request format is one s-expression per line, so an unescaped newline --
    routine in a spreadsheet cell -- would split one operation into two and the
    remainder would be read as a separate operation. Control characters are
    therefore escaped or removed, never passed through.
    """
    text = str(value)
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(" ")  # other control characters have no DXF meaning
        else:
            out.append(ch)
    escaped = "".join(out)
    if len(escaped) > MAX_STRING_CHARS:
        raise AutoLISPExecutionError(
            f"String parameter is longer than {MAX_STRING_CHARS} characters.",
            details={"length": len(escaped), "head": escaped[:80]},
        )
    return f'"{escaped}"'


def _lisp_number(value: float, key: str) -> str:
    """Reject anything that would not parse as an AutoLISP number."""
    number = float(value)
    if not math.isfinite(number):
        raise AutoLISPExecutionError(
            f"Parameter {key!r} is not a finite number ({value!r}); refusing to serialise.",
            details={"key": key},
        )
    if abs(number) > MAX_ABS_VALUE:
        raise AutoLISPExecutionError(
            f"Parameter {key!r} is {number:g}, beyond the serialisable range.",
            details={"key": key, "limit": MAX_ABS_VALUE},
        )
    if key in INTEGER_KEYS:
        return str(int(number))
    return f"{number:.9f}" if key == "bulges" else f"{number:.6f}"


def _lisp_value(value: Any, key: str) -> str:
    if isinstance(value, bool):
        return "T" if value else "nil"
    if isinstance(value, (int, float)):
        return _lisp_number(value, key)
    if isinstance(value, str):
        return _lisp_string(value)
    if isinstance(value, (list, tuple)):
        return "(" + " ".join(_lisp_value(v, key) for v in value) + ")"
    if value is None:
        return "nil"
    raise AutoLISPExecutionError(
        f"Cannot serialise parameter {key!r} of type {type(value).__name__} to AutoLISP.",
        details={"key": key},
    )


def _lisp_entry(key: str, value: Any) -> str:
    """Scalars become dotted pairs; sequences become plain lists."""
    if isinstance(value, (list, tuple)):
        return f"({_lisp_string(key)} " + " ".join(_lisp_value(v, key) for v in value) + ")"
    return f"({_lisp_string(key)} . {_lisp_value(value, key)})"


def write_request(program: ExecutionProgram, request_path: Path) -> Path:
    """Header line, then one line per primitive."""
    header = "(" + " ".join(
        [
            _lisp_entry("job_id", program.job_id),
            _lisp_entry("plan_hash", program.plan_hash),
            _lisp_entry("schema_version", "2.0"),
            _lisp_entry("units", program.units),
            _lisp_entry("op_count", len(program.primitives)),
        ]
    ) + ")"

    lines = [header]
    for primitive in program.primitives:
        entries = [_lisp_entry("id", primitive.id), _lisp_entry("op", primitive.kind)]
        if primitive.layer is not None:
            entries.append(_lisp_entry("layer", primitive.layer))
        entries += [_lisp_entry(k, v) for k, v in primitive.params.items()]
        lines.append("(" + " ".join(entries) + ")")

    request_path.parent.mkdir(parents=True, exist_ok=True)
    request_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log.info("wrote request with %d primitives -> %s", len(program.primitives), request_path.name)
    return request_path


def check_library(autolisp_dir: Path) -> list[str]:
    return [str(autolisp_dir / rel) for rel in LIBRARY_FILES if not (autolisp_dir / rel).is_file()]


def write_driver(
    *,
    driver_path: Path,
    autolisp_dir: Path,
    request_path: Path,
    response_path: Path,
    reload_library: bool = False,
) -> Path:
    """A tiny .lsp file so SendCommand only carries one short expression.

    SendCommand is length-limited in some AutoCAD versions. The driver lives in
    the AutoLISP folder rather than the job folder so that exactly one
    directory has to be trusted in AutoCAD, instead of every output directory.

    The library is loaded only when it is not already in the session --
    re-loading costs several seconds per job. Set AUTOLISP_RELOAD=1 while
    editing .lsp files.
    """
    missing = check_library(autolisp_dir)
    if missing:
        raise AutoLISPExecutionError(
            "AutoLISP library files are missing.", details={"missing": missing}
        )

    # Containment: the driver is the one file AutoCAD executes, so its path must
    # resolve inside the approved run directory. A job id is never allowed to
    # steer it elsewhere via traversal.
    run_dir = (autolisp_dir / "_run").resolve()
    resolved = driver_path.resolve()
    if resolved.parent != run_dir or resolved.suffix.lower() != ".lsp":
        raise AutoLISPExecutionError(
            "Refusing to write a driver outside the approved AutoLISP run directory.",
            details={"driver_path": str(resolved), "allowed_dir": str(run_dir)},
        )

    loader = autolisp_dir / "loader.lsp"
    body = "\n".join(
        [
            ";; Generated per job. Safe to delete.",
            f'(setq *AI-CAD-DIR* "{lisp_path(autolisp_dir)}/")',
            f'(if (or {"T" if reload_library else "nil"} (not ai:run-file))',
            f'  (load "{lisp_path(loader)}"))',
            f'(ai:run-file "{lisp_path(request_path)}" "{lisp_path(response_path)}")',
            "(princ)",
            "",
        ]
    )
    driver_path.parent.mkdir(parents=True, exist_ok=True)
    driver_path.write_text(body, encoding="utf-8")
    return driver_path


def wait_for_response(
    response_path: Path, timeout_s: float, poll_interval_s: float = 0.25
) -> dict:
    """Poll for the renamed response file and parse it.

    AutoLISP writes ``<response>.tmp`` and renames it, so a file that exists is
    complete. A short re-read loop still covers rename latency.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if response_path.is_file():
            for _ in range(10):
                try:
                    return json.loads(response_path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    time.sleep(0.1)
            raise AutoLISPExecutionError(
                "Response file is present but not valid JSON.",
                details={
                    "path": str(response_path),
                    "head": response_path.read_text(encoding="utf-8", errors="replace")[:500],
                },
            )
        time.sleep(poll_interval_s)

    raise ExecutionTimeoutError(
        f"AutoCAD did not acknowledge the plan within {timeout_s:.0f}s. "
        "Look at the AutoCAD window: the usual causes are a modal "
        "'Security - Unsigned Executable File' dialog (the AutoLISP folder is "
        "not in TRUSTEDPATHS -- run 'python main.py trust-path'), a command "
        "left active at the command line, or a licensing prompt.",
        details={"expected_response": str(response_path)},
    )
