"""AI-assisted semantic requirement review.

The deterministic verifier settles anything countable. What it cannot settle --
"is the title block in the right place", "does this read as a setting-out
drawing" -- is left ``unverifiable`` rather than assumed.

This module asks the model about those leftovers only, and its verdicts are
clearly labelled ``ai_assisted``. It can never overturn arithmetic: a count
that came up short stays short.

One small API call, with a summary rather than the plan, so the check costs a
fraction of planning.
"""

from __future__ import annotations

import json
from collections import Counter

from domain.models import DrawingPlan, RequirementReport
from domain.validators import merge_semantic_review
from infrastructure.ai.openai_client import OpenAIClient
from infrastructure.ai.prompts import SEMANTIC_REVIEW_PROMPT
from infrastructure.logging.setup import get_logger

log = get_logger("ai.requirement_checker")


def _operation_summary(plan: DrawingPlan) -> list[str]:
    """A compact, factual digest: type, layer, requirement claims, size."""
    lines: list[str] = []
    for op in plan.operations:
        parts = [f"{op.id}: {op.type}"]
        layer = getattr(op, "layer", None) or getattr(op, "name", None)
        if layer:
            parts.append(f"layer={layer}")
        dataset = getattr(op, "dataset", None)
        if dataset:
            parts.append(f"dataset={dataset}")
        text = getattr(op, "text", None)
        if text:
            parts.append(f"text={text[:40]!r}")
        if op.satisfies:
            parts.append(f"satisfies={','.join(op.satisfies)}")
        lines.append("  ".join(parts))
    return lines


def review(
    client: OpenAIClient, plan: DrawingPlan, report: RequirementReport
) -> RequirementReport:
    """Resolve the ``unverifiable`` requirements, or leave them unresolved."""
    pending = [c for c in report.coverage if c.status == "unverifiable"]
    if not pending:
        return report

    counts = Counter(op.type for op in plan.operations)
    payload = {
        "drawing": plan.drawing_name,
        "user_request": plan.user_prompt[:600],
        "requirements_to_judge": [
            {"id": c.requirement_id, "text": c.text, "kind": c.kind} for c in pending
        ],
        "operation_counts": dict(counts),
        "operations": _operation_summary(plan)[:60],
    }

    try:
        turn = client.chat(
            [
                {"role": "system", "content": SEMANTIC_REVIEW_PROMPT},
                {"role": "user", "content": json.dumps(payload, separators=(",", ":"))},
            ]
        )
        verdicts = json.loads((turn.content or "{}").strip().strip("`").removeprefix("json"))
    except Exception as exc:
        # A failed review leaves the requirements unverifiable, which is the
        # honest outcome. It never silently marks them satisfied.
        log.warning("semantic requirement review failed: %s", exc)
        for item in pending:
            item.note = f"semantic review unavailable ({type(exc).__name__}); needs manual check"
        return report

    if not isinstance(verdicts, dict):
        log.warning("semantic review returned %s, not an object", type(verdicts).__name__)
        return report

    merged = merge_semantic_review(report, verdicts)
    log.info(
        "semantic review resolved %d of %d unverifiable requirement(s)",
        sum(1 for c in merged.coverage if c.method == "ai_assisted"),
        len(pending),
    )
    return merged
