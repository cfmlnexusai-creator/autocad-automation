"""Inventory client samples and run bounded, sequential acceptance through the CLI workflow."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
import shutil
import sys
import time
from collections import Counter
from dataclasses import dataclass, asdict, field
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import container
from application.workflows.drawing_workflow import new_job_id
from config.settings import Settings
from domain.tables import format_cell
from infrastructure.autocad.drawing_verifier import (
    compare_saved_model_space,
    compare_saved_values_to_source,
)
from infrastructure.autocad.dwg_inspector import inspect_dwg
from infrastructure.files import reader_for, supported_suffixes
from infrastructure.logging.setup import configure


SCHEDULE_FIELDS = ("bar_mark", "bar_designation", "diameter_mm", "member_count",
                   "bars_per_member", "total_bars", "cut_length_mm", "shape_code")
SYNTHETIC_PROMPTS = {
    "poc1_column_schedule": "Draw the ground floor column layout with grid lines, column tags and overall dimensions",
    "poc2_mechanical_plate": "Draw the mounting plate outline and all seven holes at their specified positions and diameters.",
    "poc3_equipment_layout": "Draw the equipment footprints and reference labels in millimetres from the setting-out workbook.",
    "sample_columns": "Draw each column footprint from its source position and dimensions, with its source tag.",
    "irregular_columns": "Draw each column footprint and source tag at its original position, preserving the irregular arrangement.",
}


@dataclass
class Sample:
    id: str
    input: str
    prompt: str
    category: str
    client: bool
    reference: str | None = None
    records: int | None = None
    source: dict = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)
    acceptance: list[str] = field(default_factory=list)
    support: str = "available"


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def save_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2, ensure_ascii=False)


def inventory() -> list[Sample]:
    client = ROOT / "sample-inputs"
    samples = []
    for path in sorted((client / "inputs").glob("*.json")):
        data = read_json(path)
        prompt_file = client / "prompts" / f"{path.stem}.txt"
        prompt = prompt_file.read_text(encoding="utf-8-sig").strip() if prompt_file.is_file() else ""
        common = dict(id=path.stem, input=str(path), prompt=prompt, client=True)
        if "bars" in data:
            rows = data["bars"]
            missing = []
            if data.get("units") != "mm":
                missing.append("Schedule units must be confirmed in millimetres")
            if not rows:
                missing.append("Source schedule has no bar records")
            for index, row in enumerate(rows, start=1):
                if any(row.get(key) in (None, "") for key in SCHEDULE_FIELDS):
                    missing.append(f"Schedule row {index} has a missing display value")
                elif not isinstance(row["bar_mark"], str):
                    missing.append(f"Schedule row {index} needs the original identifier as text")
            samples.append(Sample(
                **common, category="schedule", records=len(rows), missing=missing,
                source={"units": data.get("units"), "sheet": "bars", "fields": SCHEDULE_FIELDS,
                        "prompt_file": str(prompt_file)},
                capabilities=["data-driven table", "lines", "text", "layers"],
                acceptance=["All source values in order", "Eight named fields", "Review label",
                            "Rules and text bounds", "Verified saved DWG"],
            ))
            continue
        source = data.get("source", {})
        reference = source.get("reference_image")
        missing = list(data.get("missing_information", []))
        if data.get("ready_for_exact_cad_generation") is not True and not missing:
            missing.append("Confirmed model-space geometry for the requested view")
        view = data.get("view_type", "view")
        samples.append(Sample(
            **common, category=view, records=len(data.get("reinforcement_schedule") or []),
            reference=str(client / "references" / reference) if reference else None,
            source={"units": data.get("units"), "dimensions": data.get("dimensions"),
                    "paper_reference": source, "prompt_file": str(prompt_file)},
            missing=missing,
            capabilities=["layers", "model-space geometry", "dimensions", "view annotations"]
                         + (["reinforcement placement"] if view != "keyplan" else ["grid axes"]),
            acceptance=["Match engineering geometry, annotations and reference view",
                        "Preserve verified dimensions and placements"],
            support="partial",
        ))
    for path in sorted((ROOT / "inputs").iterdir()):
        if path.suffix.lower() not in supported_suffixes():
            continue
        sample = Sample(
            id=path.stem, input=str(path), prompt=SYNTHETIC_PROMPTS.get(path.stem, ""),
            category="synthetic", client=False, capabilities=["data-driven geometry", "text", "layers"],
            acceptance=["Source geometry and labels", "Verified saved DWG"],
        )
        try:
            checked = reader_for(str(path)).inspect(str(path))
            sample.source = {"format": checked.format, "sheets": [
                {"name": s.name, "rows": s.rows, "columns": s.columns, "header_row": s.header_row}
                for s in checked.sheets
            ]}
            primary = next((s for s in checked.sheets if s.name == "holes"), checked.sheets[0])
            sample.records = primary.rows - (primary.header_row or 1)
        except Exception as exc:
            sample.missing.append(f"Input inspection failed: {exc}")
        samples.append(sample)
    for sample in samples:
        if not sample.prompt:
            sample.missing.append("Corresponding natural-language prompt")
    return samples


def saved_schedule_comparison(sample, plan, program, dataset_store):
    """Check the expanded schedule against the unmodified source JSON."""
    source = read_json(sample.input)["bars"]
    tables = [op for op in plan.operations if op.type == "draw_table_from_data"]
    if len(tables) != 1 or any(op.type not in {"draw_table_from_data", "create_layer"}
                               for op in plan.operations):
        return ["Expected one schedule table and its layer setup"]
    table = tables[0]
    dataset = dataset_store.load(plan.job_id, table.dataset)
    input_rows = reader_for(sample.input).rows(sample.input, "bars")
    headers = [str(value) for value in input_rows[0]]
    # A derived field (an index or a calculation) has no source column, so it
    # cannot be traced back to a header. Only mapped fields are comparable.
    source_fields = {
        field.field: headers[field.resolve_index(headers)]
        for field in dataset.fields
        if field.source_header is not None or field.source_column_index is not None
    }
    columns = [source_fields.get(column.field) for column in table.columns]
    issues = []
    if tuple(columns) != SCHEDULE_FIELDS:
        issues.append(f"Source field order differs: {columns!r}")
    if dataset.sheet != "bars" or Path(dataset.source_file).resolve() != Path(sample.input).resolve():
        issues.append("Table source differs from the original file and bars array")
    if table.subtitle != "SOURCE SCHEDULE - FOR REVIEW" and table.title != "SOURCE SCHEDULE - FOR REVIEW":
        issues.append("Required review label missing")
    expected = {(row, col): format_cell(record[key]) for row, record in enumerate(source)
                for col, key in enumerate(SCHEDULE_FIELDS)}
    actual = {}
    for primitive in program.primitives:
        origin = primitive.derivation or {}
        if primitive.plan_operation_id == table.id and origin.get("part") == "cell":
            key = (origin["row_index"], origin["column_index"])
            if key in actual or origin.get("source_row") != key[0] + 2:
                issues.append(f"Unexpected or duplicate source row identity at cell {key}")
            actual[key] = primitive.params["text"]
    if expected != actual:
        issues.append(f"Source cells differ: {sum(actual.get(k) != v for k, v in expected.items())} "
                      f"mismatches, {len(set(actual) - set(expected))} extra cells")
    return issues


#: Blockers that a code change or a fresh budget can clear. A missing input or
#: an unsupported capability is not one of them.
RETRYABLE_BLOCKERS = {"BLOCKED_BUDGET", "BLOCKED_ENVIRONMENT"}


def compare_synthetic_geometry(sample: Sample, native: dict, tolerance: float) -> dict:
    """Compare synthetic fixture geometry directly with the input, without the AI plan."""
    def close(a, b):
        return all(math.isclose(x, y, abs_tol=tolerance, rel_tol=0)
                   for x, y in zip(a, b, strict=True))

    def matches(expected, actual):
        remaining = list(actual)
        for target in expected:
            for index, candidate in enumerate(remaining):
                if close(target, candidate):
                    remaining.pop(index)
                    break
            else:
                return False
        return not remaining

    def boxes(model):
        for entity in model:
            geometry = entity["geometry"]
            if entity["type"] != "AcDbPolyline" or not geometry.get("Closed"):
                continue
            coordinates = geometry.get("Coordinates", [])
            x, y = coordinates[::2], coordinates[1::2]
            if (len(x) == 4 and len(set(x)) == len(set(y)) == 2
                    and len(set(zip(x, y))) == 4
                    and not any(geometry.get("Bulges", []))):
                yield min(x), min(y), max(x), max(y)

    model = native["model_space"]
    problems = []
    anchor = None
    if Path(sample.input).suffix.lower() == ".json":
        source = read_json(sample.input)
        if "holes" not in source or "plate" not in source:
            return {"passed": False, "issues": ["Unknown synthetic JSON geometry contract"]}
        expected = [(row["x"], row["y"], row["diameter"] / 2) for row in source["holes"]]
        actual = [(*e["geometry"]["Center"][:2], e["geometry"]["Radius"])
                  for e in model if e["type"] == "AcDbCircle"]
        if not matches(expected, actual):
            problems.append("Saved hole centers or diameters differ from the source")
        plate = source["plate"]
        if not matches([(0, 0, plate["width"], plate["height"])], boxes(model)):
            problems.append("Saved plate outline differs from the source dimensions")
        count = len(expected) + 1
    else:
        reader = reader_for(sample.input)
        sheet = reader.inspect(sample.input).sheets[0]
        source = reader.rows(sample.input, sheet.name)
        header = source[sheet.header_row - 1]
        if all(field in header for field in ("X", "Y", "Width", "Depth")):
            fields = ("X", "Y", "Width", "Depth")
            scale, allowed_anchors = 1, ("center", "corner")
        elif all(field in header for field in
                 ("Easting (m)", "Northing (m)", "Plan Width (m)", "Plan Depth (m)")):
            fields = ("Easting (m)", "Northing (m)", "Plan Width (m)", "Plan Depth (m)")
            scale, allowed_anchors = 1000, ("center", "corner")
        else:
            return {"passed": False, "issues": ["Unknown synthetic spreadsheet geometry contract"]}

        indices = [header.index(field) for field in fields]
        records = [tuple(float(row[i]) * scale for i in indices)
                   for row in source[sheet.header_row:] if any(v is not None for v in row)]
        actual = list(boxes(model))
        for candidate in allowed_anchors:
            expected = []
            for x, y, width, height in records:
                left = x - width / 2 if candidate == "center" else x
                bottom = y - height / 2 if candidate == "center" else y
                expected.append((left, bottom, left + width, bottom + height))
            if matches(expected, actual):
                anchor = candidate
                break
        count = len(records)
        if anchor is None:
            problems.append("Saved footprints differ from the source coordinates or dimensions")
        if "grid lines" in sample.prompt.casefold():
            vertical, horizontal = [], []
            minimum = [min(row[axis] for row in records) for axis in (0, 1)]
            maximum = [max(row[axis] for row in records) for axis in (0, 1)]

            def spans(start, end, axis):
                return (min(start[axis], end[axis]) <= minimum[axis] + tolerance
                        and max(start[axis], end[axis]) >= maximum[axis] - tolerance)

            for entity in model:
                if entity["type"] != "AcDbLine":
                    continue
                start, end = entity["geometry"]["StartPoint"], entity["geometry"]["EndPoint"]
                if close((start[0],), (end[0],)) and not close((start[1],), (end[1],)):
                    if spans(start, end, 1):
                        vertical.append((start[0],))
                    else:
                        problems.append("Saved vertical grid line does not cover the source extents")
                if close((start[1],), (end[1],)) and not close((start[0],), (end[0],)):
                    if spans(start, end, 0):
                        horizontal.append((start[1],))
                    else:
                        problems.append("Saved horizontal grid line does not cover the source extents")
            for index, positions in enumerate((vertical, horizontal)):
                expected = sorted({(row[index],) for row in records})
                if not matches(expected, positions):
                    problems.append("Saved grid lines differ from the distinct source coordinates")
                count += len(expected)

    return {"passed": not problems, "issues": problems,
            "source_geometry_expected": count, "source_coordinate_anchor": anchor}


class BudgetStop(Exception):
    pass


@dataclass
class Budget:
    limit: float
    max_calls: int
    spent: float = 0.0

    def guard(self, settings, client, request, reserved):
        if client.request_attempts >= self.max_calls:
            raise BudgetStop("Per-sample request limit reached")
        # Conservative estimate based on serialized bytes plus protocol overhead.
        # Reserve uncached input and the completion ceiling before dispatch.
        prompt_bound = len(json.dumps(request, ensure_ascii=True).encode("ascii")) + 2048
        cost_bound = settings.price_for(client.model, prompt_bound, request["max_completion_tokens"])
        if self.spent + cost_bound > self.limit:
            raise BudgetStop("Remaining estimated budget cannot cover another request")
        reserved[:] = [cost_bound]


def run_sample(sample, attempt, base, budget, args):
    settings = Settings.load()
    settings.cad_lock_root = base
    settings.outputs_dir = attempt / "jobs"
    settings.logs_dir = attempt / "logs"
    settings.max_requirement_corrections = 1
    job_id = new_job_id("ACCEPT")
    job = settings.job_dir(job_id)
    configure(settings.logs_dir, job_id, settings.log_level)
    begin = time.perf_counter()
    stage = "AI_PLANNING"
    row = {"status": "FAIL_AI_PLANNING", "job": str(job), "dwg": None,
           "stages": {}, "reference_comparison": "pending"}
    reserved = []
    save_json(attempt / "attempt.json", {"sample": asdict(sample), "job_id": job_id})
    try:
        with container.planning_session(settings) as (workflow, _mcp):
            client = workflow.planner.client
            spent_before = budget.spent
            # Usage between requests is charged in the same accounting used for the trace.
            def budgeted(request):
                usage = client.usage
                budget.spent = spent_before + settings.price_for(
                    client.model, usage.prompt_tokens, usage.completion_tokens, usage.cached_tokens)
                budget.guard(settings, client, request, reserved)
                checkpoint = attempt / "budget_checkpoint.json"
                pending = checkpoint.with_suffix(".tmp")
                pending.write_text(json.dumps({"confirmed_usd": budget.spent - spent_before,
                                               "reserved_usd": reserved[-1]}), encoding="utf-8")
                pending.replace(checkpoint)

            client.before_request = budgeted
            try:
                outcome = workflow.plan(sample.prompt, [sample.input], job_id=job_id)
            finally:
                usage = client.usage
                cost = settings.price_for(client.model, usage.prompt_tokens,
                                          usage.completion_tokens, usage.cached_tokens)
                unreported = reserved[-1] if reserved and client.request_attempts > usage.calls else 0.0
                budget.spent = spent_before + cost + unreported
                row["usage"] = {"api_calls": client.request_attempts, "input_tokens": usage.prompt_tokens,
                                "cached_tokens": usage.cached_tokens,
                                "output_tokens": usage.completion_tokens, "estimated_cost_usd": cost,
                                "budget_charge": cost + unreported}
            row["timings_ms"] = outcome.timings_ms
            row["correction_rounds"] = outcome.correction_rounds
            trace_file = job / "ai_tool_trace.json"
            if trace_file.is_file():
                row["mcp_tool_calls"] = read_json(trace_file).get("tool_calls")
            row["stages"]["ai_planning"] = True
            plan, validation, requirements = outcome.plan, outcome.validation, outcome.requirements
            stage = "VALIDATION"
            row["stages"]["validation"] = validation.passed
            if not validation.passed:
                raise ValueError(validation.as_feedback())
            stage = "REQUIREMENTS"
            row["stages"]["requirements"] = bool(requirements and requirements.passed)
            if requirements:
                row["requirement_verification"] = {
                    "counts": requirements.counts(),
                    "invariants": [
                        {"invariant": item["invariant"], "status": item["status"],
                         "values_checked": item.get("checked")}
                        for item in requirements.invariants
                    ],
                }
            if not requirements or not requirements.passed:
                raise ValueError(requirements.as_feedback() if requirements else "Missing requirement report")
            program = workflow.execution.expand(plan)
            if sample.category == "schedule":
                stage = "REFERENCE_COMPARISON"
                problems = saved_schedule_comparison(sample, plan, program, workflow.datasets)
                if problems:
                    raise ValueError("; ".join(problems))
                row["reference_comparison"] = "original schedule JSON matched"
            stage = "CAD_EXECUTION"
            if args.stage == "plan":
                row.update(status="NOT_RUN", reason="Planning passed; CAD stage was not selected")
                return row
            if sample.category == "schedule":
                save_json(job / "reference_comparison_report.json",
                          {"passed": True, "source": sample.input, "method": "source-cell comparison"})
            stage = "CAD_EXECUTION"
            execution = workflow.execution.execute(
                plan, grant_approval="cli_flag",
                approval_context=workflow.plans.context_hashes(plan), timings=outcome.timings_ms,
            )
            row["stages"]["cad_execution"] = execution.status == "success"
            row["dwg"] = execution.drawing_path
            if not execution.cad_verified or not row["dwg"]:
                raise ValueError("AutoCAD did not produce a verified drawing")
        stage = "CAD_VERIFICATION"
        dwg = Path(row["dwg"])
        with dwg.open("rb") as source:
            before = hashlib.file_digest(source, "sha256").hexdigest()
        native = inspect_dwg(dwg, settings)
        save_json(job / "native_entities.json", native)
        with dwg.open("rb") as source:
            after = hashlib.file_digest(source, "sha256").hexdigest()
        native_result = compare_saved_model_space(program, execution, native, settings.geometry_tolerance_mm)
        if before != after:
            native_result["issues"].append("DWG checksum changed during inspection")
            native_result["passed"] = False
        # The program-to-drawing comparison above cannot show that the program
        # said the right thing: both sides derive from the same expansion. This
        # closes the loop from the source cells to the saved file.
        datasets = workflow.datasets.load_all(plan.job_id, plan.datasets)
        source_result = compare_saved_values_to_source(
            program, datasets, native, settings.geometry_tolerance_mm)
        save_json(job / "saved_dwg_verification.json", {
            "dwg": str(dwg), "sha256": before, "insunits": native["insunits"],
            "model_space_entities": len(native["model_space"]),
            "entity_types": dict(Counter(e["type"] for e in native["model_space"])),
            "layers": sorted({e["layer"] for e in native["model_space"]}),
            "program_comparison": native_result,
            "source_value_comparison": source_result,
            "passed": native_result["passed"] and source_result["passed"],
        })
        row["stages"]["dwg_verification"] = native_result["passed"]
        row["stages"]["saved_source_values"] = source_result["passed"]
        row["saved_source_values_checked"] = source_result["values_checked"]
        if not native_result["passed"]:
            raise ValueError("; ".join(native_result["issues"][:8]))
        if not source_result["passed"]:
            raise ValueError("; ".join(source_result["issues"][:8]))
        if sample.reference:
            stage = "REFERENCE_COMPARISON"
            raise ValueError("A view-specific engineering comparison has not been established")
        if not sample.client:
            stage = "REFERENCE_COMPARISON"
            if sample.category == "pile-cap-detail":
                from infrastructure.autocad.pile_cap_verification import render_preview, source_checks

                response = read_json(job / "response.json")
                source_geometry = source_checks(read_json(sample.input), native, response)
                source_sha256 = hashlib.sha256(Path(sample.input).read_bytes()).hexdigest()
                if source_sha256 != datasets["pile_cap_detail"].records[0]["sha256"]:
                    source_geometry["passed"] = False
                    source_geometry["issues"].append("Source changed after planning.")
                source_geometry.update(source_sha256=source_sha256, dwg_sha256=before)
                if source_geometry["passed"]:
                    render_preview(native, response, job / "preview.svg")
            else:
                source_geometry = compare_synthetic_geometry(sample, native, settings.geometry_tolerance_mm)
            save_json(job / "reference_comparison_report.json", source_geometry)
            row["stages"]["source_geometry"] = source_geometry["passed"]
            if not source_geometry["passed"]:
                raise ValueError("; ".join(source_geometry["issues"]))
            row["reference_comparison"] = "saved geometry matched the synthetic source"
        verified = attempt.parents[2] / "verified_drawings" / sample.id / attempt.name / dwg.name
        verified.parent.mkdir(parents=True, exist_ok=False)
        shutil.copy2(dwg, verified)
        row.update(status="PASS_VERIFIED", reason="", candidate_dwg=str(dwg), dwg=str(verified))
    except BudgetStop as exc:
        row.update(status="BLOCKED_BUDGET", reason=str(exc))
    except Exception as exc:
        layer = getattr(exc, "layer", "")
        environment = stage == "AI_PLANNING" and getattr(exc, "code", "") in {
            "AI_UNAVAILABLE", "MCP_CLIENT_ERROR",
        }
        row.update(status="BLOCKED_ENVIRONMENT" if environment else f"FAIL_{stage}",
                   reason=str(exc), error_layer=layer)
    finally:
        row["total_ms"] = round((time.perf_counter() - begin) * 1000)
        save_json(attempt / "result.json", row)
    return row


def _stage(row, key):
    value = row.get("stages", {}).get(key)
    return {True: "pass", False: "fail", None: "not reached"}[value]


def write_reports(folder, rows, sources, budget):
    counts = dict(sorted(Counter(row["status"] for row in rows).items()))
    save_json(folder / "acceptance_report.json", {"counts": counts, "source_files": sources,
                                                  "estimated_budget_charge": budget.spent,
                                                  "samples": rows})
    keys = ("id", "input", "prompt", "category", "client", "status", "reason", "dwg",
            "stages", "usage", "total_ms", "reference_comparison")
    with (folder / "acceptance_summary.csv").open("x", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, keys, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    live = [row for row in rows if row["status"] == "PASS_VERIFIED"]
    failed = [row for row in rows if row["status"].startswith("FAIL_")]
    blocked = [row for row in rows if row["status"].startswith("BLOCKED_")]
    not_run = [row for row in rows if row["status"] == "NOT_RUN"]
    total_ms = sum(int(row.get("total_ms") or 0) for row in rows)

    def usage(row, key):
        return row.get("usage", {}).get(key)

    with (folder / "acceptance_report.md").open("x", encoding="utf-8") as output:
        output.write("# CAD sample acceptance\n\n")
        output.write(f"- Samples discovered: **{len(rows)}**\n")
        output.write(f"- Live-verified (PASS_VERIFIED): **{len(live)}**\n")
        output.write(f"- Failed: **{len(failed)}**\n")
        output.write(f"- Blocked: **{len(blocked)}**\n")
        output.write(f"- Not run: **{len(not_run)}**\n")
        output.write(f"- Estimated API charge: **USD {budget.spent:.6f}**"
                     f" of an authorized USD {budget.limit:.2f}\n")
        output.write(f"- Total acceptance duration: **{total_ms / 1000:.1f} s**\n\n")
        output.write("## Status counts\n\n")
        output.write("\n".join(f"- {key}: {count}" for key, count in counts.items()) + "\n\n")

        output.write("## Summary table\n\n")
        output.write("| Sample | Category | Status | Saved DWG or blocker |\n"
                     "| --- | --- | --- | --- |\n")
        for row in rows:
            note = (row.get("reason") or row.get("dwg") or "").replace("|", "/").replace("\n", " ")
            output.write(f"| {row['id']} | {row['category']} | {row['status']} | {note[:180]} |\n")

        output.write("\n## Per-sample detail\n")
        for row in rows:
            output.write(f"\n### {row['id']}  -  {row['status']}\n\n")
            output.write(f"- Input file: `{row['input']}`\n")
            output.write(f"- Original prompt: {row['prompt'] or '(none supplied)'}\n")
            output.write(f"- Drawing category: {row['category']}"
                         f" ({'client' if row['client'] else 'synthetic'})\n")
            output.write(f"- Source-data completeness: "
                         f"{'complete' if not row.get('missing') else '; '.join(row['missing'])}\n")
            output.write(f"- Required capabilities: {', '.join(row.get('capabilities') or [])}\n")
            output.write(f"- Live AI planning: {_stage(row, 'ai_planning')}\n")
            output.write(f"- Plan validation: {_stage(row, 'validation')}\n")
            output.write(f"- Requirement verification: {_stage(row, 'requirements')}\n")
            verification = row.get("requirement_verification") or {}
            if verification:
                output.write(f"    - requirement statuses: {verification.get('counts')}\n")
                for item in verification.get("invariants") or []:
                    output.write(f"    - invariant `{item['invariant']}`: {item['status']}"
                                 f" ({item.get('values_checked')} value(s) checked"
                                 " against the source file)\n")
            output.write(f"- AutoCAD execution: {_stage(row, 'cad_execution')}\n")
            output.write(f"- Saved DWG: {row.get('dwg') or 'none'}\n")
            output.write(f"- Independent DWG inspection: {_stage(row, 'dwg_verification')}\n")
            output.write(f"- Saved source values re-checked: "
                         f"{_stage(row, 'saved_source_values')}"
                         f" ({row.get('saved_source_values_checked', 0)} value(s))\n")
            output.write(f"- Reference comparison: {row.get('reference_comparison', 'n/a')}\n")
            output.write(f"- API calls: {usage(row, 'api_calls')}"
                         f" | MCP tool calls: {row.get('mcp_tool_calls')}\n")
            output.write(f"- Tokens: input {usage(row, 'input_tokens')},"
                         f" cached {usage(row, 'cached_tokens')},"
                         f" output {usage(row, 'output_tokens')}\n")
            cost = usage(row, "estimated_cost_usd")
            output.write(f"- Estimated API cost: "
                         f"{('USD %.6f' % cost) if cost is not None else 'none'}\n")
            timings = row.get("timings_ms") or {}
            output.write(f"- Planning duration: {timings.get('ai_planning', 0)} ms"
                         f" | CAD execution: {timings.get('total_execution', 0)} ms"
                         f" | Total: {row.get('total_ms', 0)} ms\n")
            output.write(f"- Correction rounds: {row.get('correction_rounds', 0)}\n")
            output.write(f"- Final status: **{row['status']}**\n")
            if row.get("reason"):
                detail = row["reason"].replace("\n", "\n      ")
                output.write(f"- Remaining blocker:\n\n      {detail[:2000]}\n")
            output.write(f"- Job artifacts: {row.get('job') or 'none'}\n")

        if sources:
            output.write("\n## Recorded original client sources\n\n")
            for item in sources:
                output.write(f"- `{item['path']}`"
                             f" available={item.get('available')}"
                             f" sha256={item.get('sha256', 'n/a')}\n")
                for key in ("cad_members", "model_space_entities", "units_code",
                            "reference_scope"):
                    if key in item:
                        output.write(f"    - {key}: {item[key]}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--sample")
    select.add_argument("--category")
    select.add_argument("--all", action="store_true")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--stage", choices=("offline", "plan", "cad"), default="offline")
    parser.add_argument("--budget-usd", type=float, default=0)
    parser.add_argument("--max-api-calls", type=int, default=10)
    parser.add_argument("--approve-cad", action="store_true")
    parser.add_argument("--resume", help="Existing acceptance run ID")
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--reference-file", action="append", type=Path, default=[])
    parser.add_argument("--reference-export", type=Path)
    parser.add_argument("--targeted-job", type=Path, help="Record a separate targeted live job as evidence")
    parser.add_argument("--offline-cad-job", action="append", type=Path, default=[])
    args = parser.parse_args()
    samples = inventory()
    if args.list:
        print(json.dumps([asdict(sample) for sample in samples], indent=2))
        return 0
    if args.stage == "cad" and not args.approve_cad:
        parser.error("--stage cad requires explicit developer authorization via --approve-cad")
    if args.retry_failed and not args.resume:
        parser.error("--retry-failed requires --resume")
    if args.max_api_calls < 1 or not math.isfinite(args.budget_usd) or args.budget_usd < 0:
        parser.error("Budget must be nonnegative and the request limit must be positive")
    if args.resume and not re.fullmatch(r"ACCEPTANCE-[0-9]{8}-[0-9]{6}-[a-f0-9]{4}", args.resume):
        parser.error("Invalid acceptance run ID")
    if args.sample and args.sample not in {sample.id for sample in samples}:
        parser.error("Unknown sample")
    if args.category and args.category not in {sample.category for sample in samples}:
        parser.error("Unknown category")

    base = Settings.load().outputs_dir
    run_dir = base / "acceptance" / (args.resume or new_job_id("ACCEPTANCE"))
    if args.resume and not run_dir.is_dir():
        parser.error("Acceptance run does not exist")
    prior_reports = sorted(run_dir.glob("REPORT-*/acceptance_report.json"),
                           key=lambda path: path.stat().st_mtime)
    prior = read_json(prior_reports[-1]) if prior_reports else {}
    previous = {row["id"]: row for row in prior.get("samples", [])}
    charged = float(prior.get("estimated_budget_charge", 0))
    # Read finished attempt records too, so a batch interrupted before its consolidated
    # report can recover completed jobs and budget charges without repeating them.
    for path in sorted(run_dir.glob("attempts/*/*/result.json"), key=lambda p: p.stat().st_mtime):
        saved = read_json(path)
        previous[path.parent.parent.name] = saved
    recorded = sum(read_json(path).get("usage", {}).get("budget_charge", 0)
                   for path in run_dir.glob("attempts/*/*/result.json"))
    for checkpoint in run_dir.glob("attempts/*/*/budget_checkpoint.json"):
        if not (checkpoint.parent / "result.json").exists():
            state = read_json(checkpoint)
            recorded += state["confirmed_usd"] + state["reserved_usd"]
    budget = Budget(args.budget_usd, args.max_api_calls, max(charged, recorded))
    folder = run_dir / new_job_id("REPORT")
    folder.mkdir(parents=True)
    sources = []
    for ref in args.reference_file:
        item = {"path": str(ref.resolve()), "available": ref.is_file()}
        if ref.is_file():
            with ref.open("rb") as stream:
                item["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
            if ref.suffix.lower() == ".zip":
                with ZipFile(ref) as archive:
                    item["cad_members"] = [name for name in archive.namelist()
                                           if Path(name).suffix.lower() in {".dwg", ".pdf", ".sdi", ".xls"}]
        sources.append(item)
    if args.reference_export:
        export = read_json(args.reference_export)
        sources.append({"path": str(args.reference_export.resolve()),
                        "model_space_entities": len(export["model_space"]),
                        "units_code": export["insunits"],
                        "reference_scope": "native entity inventory; view-specific mapping unconfirmed"})
    save_json(folder / "sample_inventory.json", [asdict(sample) for sample in samples])
    supported = {"data-driven table", "lines", "text", "layers", "data-driven geometry"}
    save_json(folder / "capability_matrix.json", [
        {"capability": capability, "status": "implemented" if capability in supported else "partial",
         "required_by": [sample.id for sample in samples if capability in sample.capabilities]}
        for capability in sorted({c for sample in samples for c in sample.capabilities})
    ])
    if args.targeted_job:
        trace = read_json(args.targeted_job / "ai_tool_trace.json")
        save_json(folder / "targeted_live_job.json", {
            "job": str(args.targeted_job.resolve()), "status": "FAIL_AI_PLANNING",
            "usage": {k: v for k, v in trace.items() if k != "calls"},
            "last_tool_feedback": trace["calls"][-1]["result_preview"],
            "scope": "Separate controlled run using the original failure prompt",
        })
    offline_cad = {}
    for job in args.offline_cad_job:
        plan = read_json(job / "drawing_plan.json")
        report = read_json(job / "saved_dwg_verification.json")
        for source in plan["source_files"]:
            if Path(source).stem in SYNTHETIC_PROMPTS:
                offline_cad[Path(source).stem] = {"job": str(job.resolve()), **report}
    rows = []
    for sample in samples:
        old = previous.get(sample.id, {})
        selected = (not args.sample or sample.id == args.sample) and (
            not args.category or sample.category == args.category)
        row = {**asdict(sample), **old}
        if sample.missing:
            row.update(status="BLOCKED_MISSING_INPUT", reason="; ".join(sample.missing))
        elif not selected:
            row.setdefault("status", "NOT_RUN")
            row.setdefault("reason", "Outside selected scope")
        elif args.retry_failed and not (
            old.get("status", "").startswith("FAIL_")
            or old.get("status") in RETRYABLE_BLOCKERS
        ):
            row.setdefault("status", "NOT_RUN")
            row.setdefault("reason", "No recorded failed attempt")
        elif old.get("status") == "PASS_VERIFIED" or (
            args.resume and not args.retry_failed and old.get("status", "").startswith("FAIL_")
        ):
            pass
        elif args.stage == "offline":
            row.update(status="NOT_RUN", reason="Offline input preflight passed")
        elif budget.spent >= budget.limit:
            row.update(status="BLOCKED_BUDGET", reason="No remaining authorized estimated API budget")
        else:
            attempt = run_dir / "attempts" / sample.id / new_job_id("ATTEMPT")
            row.update(run_sample(sample, attempt, base, budget, args))
        if sample.id in offline_cad:
            row["offline_cad_regression"] = offline_cad[sample.id]
        save_json(folder / "samples" / sample.id / "input_validation.json", {
            "input": sample.input, "prompt": sample.prompt, "source": sample.source,
            "expected_records": sample.records, "missing_information": sample.missing,
            "preflight_passed": not sample.missing, "reference": sample.reference,
        })
        rows.append(row)
    write_reports(folder, rows, sources, budget)
    print(folder)
    print(dict(Counter(row["status"] for row in rows)))
    return 1 if any(
        row["status"].startswith("FAIL_")
        or args.stage != "offline" and row["status"] == "BLOCKED_BUDGET"
        for row in rows
    ) else 0


if __name__ == "__main__":
    raise SystemExit(main())
