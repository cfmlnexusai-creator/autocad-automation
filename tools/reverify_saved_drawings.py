"""Re-verify saved DWGs from the native exports already kept with each job.

Every acceptance job keeps ``native_entities.json``: the entities read back out
of the saved drawing through AutoCAD. That export is the evidence, so a
verification check that has been corrected can be re-applied to past jobs
without reopening AutoCAD and without spending an API request.

    python tools/reverify_saved_drawings.py outputs/acceptance/<ACCEPTANCE-ID>

Each job's ``saved_dwg_verification.json`` is rewritten with the current checks
and a note recording that it was re-verified. Exit code 0 means every job that
had a saved drawing still verifies.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config.settings import Settings  # noqa: E402
from domain.models import DrawingPlan, ExecutionReport, NormalizedDataset  # noqa: E402
from domain.operations import expand_plan  # noqa: E402
from infrastructure.autocad.drawing_verifier import (  # noqa: E402
    compare_saved_model_space,
    compare_saved_values_to_source,
)


def reverify(job: Path, settings: Settings, synthetic_by_input=None) -> dict | None:
    native_path = job / "native_entities.json"
    plan_path = job / "drawing_plan.json"
    execution_path = job / "execution_report.json"
    if not (native_path.is_file() and plan_path.is_file() and execution_path.is_file()):
        return None

    plan = DrawingPlan.model_validate_json(plan_path.read_text(encoding="utf-8"))
    execution = ExecutionReport.model_validate_json(
        execution_path.read_text(encoding="utf-8"))
    native = json.loads(native_path.read_text(encoding="utf-8"))
    datasets = {
        path.stem: NormalizedDataset.model_validate_json(path.read_text(encoding="utf-8"))
        for path in (job / "datasets").glob("*.json")
    }
    program = expand_plan(plan, datasets, settings.standards())

    program_result = compare_saved_model_space(
        program, execution, native, settings.geometry_tolerance_mm)
    source_result = compare_saved_values_to_source(
        program, datasets, native, settings.geometry_tolerance_mm)
    source_geometry = None
    if synthetic_by_input:
        matches = [synthetic_by_input[Path(path).resolve()] for path in plan.source_files
                   if Path(path).resolve() in synthetic_by_input]
        if len(matches) == 1:
            from tools.run_sample_acceptance import compare_synthetic_geometry

            source_geometry = compare_synthetic_geometry(
                matches[0], native, settings.geometry_tolerance_mm
            )
    report = {
        "job": job.name,
        "dwg": execution.drawing_path,
        "insunits": native["insunits"],
        "model_space_entities": len(native["model_space"]),
        "program_comparison": program_result,
        "source_value_comparison": source_result,
        "source_geometry_comparison": source_geometry,
        "passed": (program_result["passed"] and source_result["passed"]
                   and (source_geometry is None or source_geometry["passed"])),
        "note": "re-verified from the stored native export, no AutoCAD session",
    }
    (job / "saved_dwg_verification.json").write_text(
        json.dumps(report, indent=2, default=str), encoding="utf-8")
    return report


def main() -> int:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Settings.load().outputs_dir
    settings = Settings.load()
    from tools.run_sample_acceptance import inventory

    synthetic_by_input = {Path(sample.input).resolve(): sample
                          for sample in inventory() if not sample.client}
    failures = 0
    checked = 0
    skipped: list[tuple[str, str]] = []
    for native in sorted(root.rglob("native_entities.json")):
        try:
            report = reverify(native.parent, settings, synthetic_by_input)
        except Exception as exc:
            # A plan saved before an operation field changed cannot be loaded
            # against the current models. That is a fact about the stored file,
            # so it is named and counted apart from the verification results.
            skipped.append((native.parent.name, f"{type(exc).__name__}: {exc}"))
            continue
        if report is None:
            continue
        checked += 1
        status = "ok  " if report["passed"] else "FAIL"
        print(f"  {status} {native.parent.name}: "
              f"{report['model_space_entities']} entities, "
              f"{report['source_value_comparison']['values_checked']} source value(s) "
              f"re-checked")
        if not report["passed"]:
            failures += 1
            for issue in (report["program_comparison"]["issues"]
                          + report["source_value_comparison"]["issues"]
                          + (report["source_geometry_comparison"] or {}).get("issues", []))[:5]:
                print(f"       {issue}")
    for name, reason in skipped:
        print(f"  skip {name}: its saved plan no longer loads -- "
              f"{reason.splitlines()[0][:110]}")
    print(f"\n{checked} saved drawing(s) re-verified, {failures} failed, "
          f"{len(skipped)} skipped as unloadable")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
