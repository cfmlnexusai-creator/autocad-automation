"""Load trusted, declarative runtime drafting procedures from the repository."""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

CATALOG = Path(__file__).resolve().parents[2] / "config" / "drafting_skills.json"


class DraftingSkill(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    triggers: tuple[str, ...]
    workflow: tuple[str, ...]
    required_information: tuple[str, ...] = ()
    operations: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    status: str


@lru_cache(maxsize=1)
def load_skills() -> tuple[DraftingSkill, ...]:
    skills = tuple(DraftingSkill.model_validate(row)
                   for row in json.loads(CATALOG.read_text(encoding="utf-8")))
    if len({skill.id for skill in skills}) != len(skills):
        raise ValueError("Duplicate runtime drafting skill IDs.")
    return skills


def select_skills(prompt: str) -> tuple[DraftingSkill, ...]:
    words = " ".join(re.sub(r"[^a-z0-9]+", " ", prompt.casefold()).split())
    matches = [(max((len(trigger) for trigger in skill.triggers
                    if f" {trigger} " in f" {words} "), default=0), skill)
               for skill in load_skills()]
    matched = sorted((item for item in matches if item[0]), key=lambda item: -item[0])
    return tuple(skill for _, skill in matched[:2])


def skill_context(prompt: str) -> tuple[str, list[dict]]:
    selected = select_skills(prompt)
    if not selected:
        return "", []
    lines = ["Apply only the relevant approved runtime drafting procedures below. "
             "Required input lists apply to the actual scoped deliverable. "
             "They do not authorize unsupported operations."]
    provenance = []
    for skill in selected:
        lines.append(f"{skill.id} {skill.version} ({skill.status})")
        lines.extend(f"- {step}" for step in skill.workflow)
        lines.append("Required information: " + ", ".join(skill.required_information))
        lines.extend(f"- Verify: {check}" for check in skill.checks)
        provenance.append({
            "id": skill.id, "version": skill.version,
            "sha256": hashlib.sha256(skill.model_dump_json().encode()).hexdigest(),
        })
    return "\n".join(lines), provenance
