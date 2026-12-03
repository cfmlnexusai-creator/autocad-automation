"""MCP tool registration.

``PLANNING_SAFE_TOOLS`` is the allow-list the AI orchestrator offers to the
model. Everything on it is read-only or produces an in-memory proposal; no tool
on this list can modify a drawing. Execution tools exist on the server for other
MCP clients, but the planner is never shown them.
"""

from interfaces.mcp.tools import drawing, geometry, inspection, planning, reference

PLANNING_SAFE_TOOLS: frozenset[str] = frozenset(
    {
        # input inspection
        "list_input_files",
        "inspect_workbook",
        "inspect_sheet",
        "read_sheet_range",
        "get_normalized_data",
        "transform_normalized_data",
        # geometry calculation
        "calculate_distance",
        "calculate_midpoint",
        "calculate_offset",
        "calculate_intersection",
        "calculate_rectangle_vertices",
        "calculate_grid_positions",
        "calculate_point_on_circle",
        "calculate_polar_positions",
        "calculate_bounding_box",
        # planning
        "get_supported_operations",
        "get_drawing_standards",
        "validate_drawing_plan",
        "find_drafting_skills",
        "query_reference_region",
        "check_pile_cap_parameters",
        "inspect_pile_cap_detail",
    }
)

#: Tools that mutate AutoCAD. Never offered during planning.
MUTATING_TOOLS: frozenset[str] = frozenset({"execute_drawing_plan"})


def register_all(mcp) -> None:
    inspection.register(mcp)
    geometry.register(mcp)
    planning.register(mcp)
    reference.register(mcp)
    drawing.register(mcp)


__all__ = ["PLANNING_SAFE_TOOLS", "MUTATING_TOOLS", "register_all"]
