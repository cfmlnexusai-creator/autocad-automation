"""AutoCAD MCP server.

Exposes reusable CAD capabilities -- input inspection, geometry calculation,
capability discovery, plan validation, drawing inspection and (separately)
execution. It is the same server the AI planner connects to over stdio, and the
same one any other MCP client can use.

It owns no business logic: every tool delegates to the application services the
CLI uses.

Run with:  python main.py mcp
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from mcp.server.fastmcp import FastMCP  # noqa: E402

from config.settings import VERSIONS, Settings  # noqa: E402
from infrastructure.logging.setup import configure, get_logger  # noqa: E402
from interfaces.mcp.tools import register_all  # noqa: E402

INSTRUCTIONS = """\
This server drives desktop AutoCAD. It does not know about any particular kind
of drawing: you compose drawings from generic CAD operations.

Planning a drawing:
1. inspect_workbook / inspect_sheet -- understand the input file. No schema is
   assumed, so read the column profiles rather than guessing from names. A
   sheet reported as values_complete holds all of its values in those profiles;
   use them and do not read it again.
2. get_normalized_data -- give a column mapping and get a named dataset back.
   Python reads the values; your mapping decides what they mean.
   Use transform_normalized_data for registered deterministic derivations.
3. get_supported_operations -- the CAD vocabulary and its JSON schemas.
4. calculate_* -- do geometry here, not in your head.
5. validate_drawing_plan -- check a draft before submitting it.

Data-driven operations take dataset field names. Use draw_table_from_data
for tabular values; it derives all presentation coordinates from the layout.

Never invent a dimension you were not given. Say so in missing_information and
set requires_clarification instead.

Nothing here modifies a drawing during planning. execute_drawing_plan draws,
and it refuses to run without explicit approval.
"""


def build_server() -> FastMCP:
    settings = Settings.load()
    configure(settings.logs_dir, "mcp-server", settings.log_level)
    log = get_logger("mcp.server")

    mcp = FastMCP(name="autocad-ai", instructions=INSTRUCTIONS)
    register_all(mcp)

    log.info(
        "autocad-ai MCP server ready (app %s, contract %s)",
        VERSIONS["app"],
        VERSIONS["mcp_contract"],
    )
    return mcp


def main() -> None:
    build_server().run(transport="stdio")


if __name__ == "__main__":
    main()
