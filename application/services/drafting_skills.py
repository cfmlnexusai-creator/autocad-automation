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


#: How many skills one request may select. Enough for a drawing that spans
#: several families -- a section that is detailed, hatched and tagged -- without
#: turning discovery into the whole catalogue.
MAX_SKILLS = 3


def _stem(word: str) -> str:
    """Fold the one inflection that matters here: an English plural.

    Deliberately not a stemmer. Anything cleverer would start matching
    unrelated words, and a skill selected on a coincidence is worse than one
    that was missed.
    """
    return word[:-1] if len(word) > 3 and word.endswith("s") else word


def _normalise(text: str) -> list[str]:
    return [_stem(word) for word in re.sub(r"[^a-z0-9]+", " ", text.casefold()).split()]


def _score(trigger_words: list[str], prompt_words: list[str]) -> float:
    """How well one trigger matches the request, or 0 for no match.

    A contiguous phrase scores on its length, so a longer and more specific
    trigger wins. The same words in another order still match, at a discount,
    so word order alone never loses a relevant skill.
    """
    if not trigger_words:
        return 0.0
    length = float(sum(len(word) for word in trigger_words))
    for index in range(len(prompt_words) - len(trigger_words) + 1):
        if prompt_words[index:index + len(trigger_words)] == trigger_words:
            return length
    if len(trigger_words) > 1 and set(trigger_words) <= set(prompt_words):
        return length * 0.6
    return 0.0


def select_skills(prompt: str) -> tuple[DraftingSkill, ...]:
    words = _normalise(prompt)
    matches = [
        (max((_score(_normalise(trigger), words) for trigger in skill.triggers),
             default=0.0), skill)
        for skill in load_skills()
    ]
    matched = sorted((item for item in matches if item[0] > 0),
                     key=lambda item: (-item[0], item[1].id))
    return tuple(skill for _, skill in matched[:MAX_SKILLS])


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
