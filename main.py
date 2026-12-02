"""Entry point. Run `python main.py --help` to list the available commands."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from interfaces.cli.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
