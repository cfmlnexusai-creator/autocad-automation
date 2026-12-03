"""Planning-safe queries over prepared native drawing context."""
from __future__ import annotations

import json
import re
from typing import Literal

from application.services.drafting_skills import select_skills
from config.settings import Settings
from domain.pile_cap import PileCapPlanInput, compose_pile_cap_plan


def register(mcp) -> None:
    @mcp.tool()
    def find_drafting_skills(intent: str) -> dict:
        """Find approved procedures relevant to a drafting intent."""
        return {"skills": [skill.model_dump() for skill in select_skills(intent)]}

    @mcp.tool()
    def check_pile_cap_parameters(parameters: PileCapPlanInput) -> dict:
        """Check supplied approved plan-view parameters and count resulting operations."""
        from collections import Counter

        try:
            operations = compose_pile_cap_plan(parameters)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "source_revision": parameters.source_revision,
                "operation_counts": dict(Counter(op.type for op in operations))}

    @mcp.tool()
    def query_reference_region(
        job_id: str, membership: Literal["inside", "crossing"] = "inside",
        entity_type: str | None = None, layer: str | None = None, offset: int = 0,
    ) -> dict:
        """Read at most 25 records from the prepared native region index for this job."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", job_id) or offset < 0:
            return {"ok": False, "error": "Invalid job ID or offset."}
        settings = Settings.load()
        path = settings.outputs_dir / job_id / "reference_index.json"
        if not path.is_file():
            return {"ok": False, "error": "No prepared region index for this job."}
        if not path.resolve().is_relative_to(settings.outputs_dir.resolve()):
            return {"ok": False, "error": "Region index must be inside job storage."}
        data = json.loads(path.read_text(encoding="utf-8"))
        records = [
            entity for entity in data[membership]
            if (entity_type is None or entity["type"] == entity_type)
            and (layer is None or entity["layer"].casefold() == layer.casefold())
        ]
        return {"ok": True, "bounds": data["bounds"], "source_sha256": data["source_sha256"],
                "count": len(records), "offset": offset, "entities": records[offset:offset + 25]}
