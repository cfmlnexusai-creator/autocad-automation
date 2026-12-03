"""Run both source-driven pile-cap details through live planning with an explicit budget."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config.settings import Settings
from tools.run_sample_acceptance import Budget, Sample, new_job_id, run_sample


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget-usd", type=float, required=True)
    parser.add_argument("--approve-cad", action="store_true")
    args = parser.parse_args()
    if not args.approve_cad or not 0 < args.budget_usd <= 0.15:
        parser.error("Use the authorized budget (0 < amount <= 0.15) and explicit CAD approval.")
    budget = Budget(args.budget_usd, 10)
    base = Settings.load().outputs_dir
    run = base / "pile-cap-demo" / new_job_id("LIVE")
    source = ROOT / "inputs" / "engineering" / "pile_cap_demo"
    prompt = (source / "prompt.txt").read_text(encoding="utf-8").strip()
    results = {}
    for name in ("pile_cap_demo", "pile_cap_variation"):
        sample = Sample(id=name, input=str(source / f"{name}.json"), prompt=prompt,
                        category="pile-cap-detail", client=False)
        attempt = run / "attempts" / name / new_job_id("ATTEMPT")
        result = run_sample(sample, attempt, base, budget, SimpleNamespace(stage="cad"))
        results[name] = result
        print(f"{name}: {result['status']}  {result.get('reason', '')}", flush=True)
        (run / "summary.json").write_text(json.dumps(
            {"samples": results, "estimated_api_spend_usd": round(budget.spent, 6)},
            indent=2), encoding="utf-8")
    print(run / "summary.json")
    return 0 if all(row["status"] == "PASS_VERIFIED" for row in results.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
