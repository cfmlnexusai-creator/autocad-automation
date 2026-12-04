"""Terminal interface.

Collects arguments, shows the plan, asks for approval and prints reports. It
never touches COM, AutoLISP or OpenAI directly.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

import container
from application.workflows.drawing_workflow import new_job_id
from config.settings import VERSIONS, Settings
from domain.exceptions import CadAutomationError
from domain.models import (
    DrawingPlan,
    ExecutionReport,
    RequirementReport,
    ValidationReport,
)
from infrastructure.files import reader_for, supported_suffixes
from infrastructure.logging.setup import configure

RULE = "-" * 70


def _flag(value: bool | None) -> str:
    return {True: "yes", False: "NO", None: "n/a"}[value]


# --------------------------------------------------------------------------- #
# presentation
# --------------------------------------------------------------------------- #


def print_plan(plan: DrawingPlan, validation: ValidationReport | None = None) -> None:
    counts = Counter(op.type for op in plan.operations)

    print()
    print(f"  DRAWING PLAN  {plan.job_id}")
    print(f"  {RULE}")
    print(f"  drawing          {plan.drawing_name}")
    print(f"  units            {plan.units}   ({plan.coordinate_system}, {plan.drawing_space} space)")
    print(f"  request          {plan.user_prompt[:200]}")
    print(f"  source files     {', '.join(plan.source_files) or '(none)'}")
    print(f"  datasets         {', '.join(plan.datasets) or '(none)'}")
    print(f"  planner          {plan.planner.model} "
          f"({plan.planner.tool_calls} tool calls, "
          f"{plan.planner.prompt_tokens + plan.planner.completion_tokens} tokens, "
          f"~${plan.planner.estimated_cost_usd:.4f})")
    print(f"  output           {plan.output.dwg_name}")
    print(f"  plan hash        {plan.plan_hash()}")
    print()
    print(f"  {len(plan.operations)} operations")
    for operation, n in sorted(counts.items()):
        print(f"    {n:>5}  {operation}")

    layers = [op.name for op in plan.operations if op.type == "create_layer"]
    if layers:
        print(f"  layers           {', '.join(layers)}")

    if plan.assumptions:
        print()
        print("  assumptions")
        for item in plan.assumptions:
            print(f"    - {item}")
    if plan.missing_information:
        print()
        print("  missing information")
        for item in plan.missing_information:
            print(f"    - {item}")

    if validation is not None:
        print()
        print(f"  validation       {'passed' if validation.passed else 'FAILED'} "
              f"({len(validation.checks_run)} checks)")
        for issue in validation.issues[:15]:
            where = f" [{issue.operation_id}]" if issue.operation_id else ""
            print(f"    {issue.severity:<8} {issue.code}{where}: {issue.message}")
    print()


def print_requirements(requirements: RequirementReport | None) -> None:
    if requirements is None:
        print("  requirements     not verified")
        return
    counts = requirements.counts()
    verdict = "complete" if requirements.passed else "INCOMPLETE"
    mode = "deterministic" if requirements.deterministic_only else "deterministic + AI-assisted"
    print()
    print(f"  REQUIREMENT COMPLETENESS  [{verdict}]  ({mode})")
    print(f"  {RULE}")
    print(f"  {counts['satisfied']} satisfied, {counts['partial']} partial, "
          f"{counts['missing']} missing, {counts['unverifiable']} unverifiable")
    for item in requirements.coverage:
        tally = f"  [{item.actual}/{item.expected}]" if item.expected is not None else ""
        flag = {"satisfied": " ok ", "partial": "PART", "missing": "MISS",
                "unverifiable": "  ??"}[item.status]
        print(f"    {flag} {item.requirement_id:<4} {item.text[:52]:<54}{tally}")
        if item.status != "satisfied" and item.note:
            print(f"         {item.note}  ({item.method})")
    for problem in requirements.contradictions:
        print(f"    CONTRADICTION  {problem}")
    # A requirement's own stated values. Shown separately from its coverage
    # status, because a requirement whose entities were counted can still be
    # drawn to the wrong size, and the counting rule has no way to say so.
    for finding in requirements.stated_values:
        missing = ", ".join(f"{value:g}" for value in finding["missing"])
        print(f"    CHECK {finding['requirement_id']:<4} states {missing}, "
              f"which nothing drawn for it expresses")
        print(f"         {finding['text'][:66]}")
    if requirements.unmapped_operations:
        print("    operations serving no stated requirement: "
              f"{requirements.unmapped_operations[:8]}")
    print()


def print_report(report: ExecutionReport) -> None:
    verification = report.verification

    print()
    print(f"  EXECUTION REPORT  {report.job_id}  [{report.outcome.upper()}]")
    print(f"  {RULE}")
    print(f"  executor         {report.executor}")
    print(f"  primitives       {report.primitives_succeeded} ok / "
          f"{report.primitives_failed} failed / {report.primitives_total} total")
    print(f"  entities created {report.entities_created}")
    print(f"  elapsed          {report.total_time_ms} ms")
    if report.job_timings_ms:
        print("  timings (ms)")
        for name, value in report.job_timings_ms.items():
            print(f"    {name:<28}{value:>8}")
    print(f"  drawing          {report.drawing_path or '(none - dry run)'}")

    print()
    print("  outcomes (reported separately -- these can disagree)")
    print(f"    plan validity          {_flag(report.plan_valid)}")
    print(f"    requirements complete  {_flag(report.requirements_passed)}")
    print(f"    CAD geometry verified  {_flag(report.cad_verified)}"
          f"{'  (' + verification.method + ')' if verification else ''}")
    print(f"    annotation complete    {_flag(report.annotation_complete)}")
    print(f"    standards compliant    {_flag(report.standards_compliant)}")
    print(f"    engineering approval   {report.human_engineering_approval}")
    if report.uncertain_completion:
        print("    UNCERTAIN COMPLETION   a command was sent but never confirmed")
    print()
    if verification:
        print(f"  verification     {'passed' if verification.passed else 'FAILED'} "
              f"({verification.geometry_checked} entities checked, "
              f"tolerance {verification.tolerance_mm}mm, method {verification.method})")
        for layer, info in list(verification.layer_mismatches.items())[:10]:
            print(f"    layer {layer}: expected {info['expected']}, found {info['actual']}")
        for item in verification.type_mismatches[:10]:
            print(f"    {item['operation_id']}: {item['problem']}")
        for item in verification.geometry_mismatches[:10]:
            print(f"    {item['operation_id']} ({item['kind']}): {'; '.join(item['problems'])}")

    for result in report.results:
        if result.status != "success":
            print(f"    {result.operation_id} {result.kind}: {result.error}")

    if report.error:
        print(f"  error            [{report.error['code']}] {report.error['message']}")
        for key, value in (report.error.get("details") or {}).items():
            print(f"    {key}: {value}")
    print()


def ask_approval(
    plan: DrawingPlan,
    validation: ValidationReport,
    requirements: RequirementReport | None = None,
) -> bool:
    print_plan(plan, validation)
    print_requirements(requirements)
    if plan.missing_information:
        print("  NOTE: the plan reports missing information. Review it carefully.")
    if not validation.passed or plan.requires_clarification or requirements is None or not requirements.passed:
        return False
    try:
        answer = input("  Approve this plan and draw it in AutoCAD? [y/N] ").strip().lower()
    except EOFError:
        print("  no terminal available for approval; pass --yes to skip the prompt")
        return False
    return answer in ("y", "yes")


def ask_clarifications(questions: list[str]) -> list[str]:
    print()
    print("  The planner needs more information before it will draw anything.")
    print(f"  {RULE}")
    answers: list[str] = []
    for index, question in enumerate(questions, 1):
        print(f"  {index}. {question}")
        try:
            answers.append(input("     > ").strip())
        except EOFError:
            answers.append("")
    print()
    return answers


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #


def cmd_doctor(args: argparse.Namespace) -> int:
    settings = Settings.load()
    configure(settings.logs_dir, "doctor", settings.log_level)
    problems = 0

    print()
    print("  ENVIRONMENT CHECK")
    print(f"  {RULE}")
    for key, value in VERSIONS.items():
        print(f"  version          {key:<18} {value}")

    for name in ("pydantic", "openpyxl", "win32com", "openai", "mcp", "anyio"):
        try:
            __import__(name)
            print(f"  package          {name:<18} ok")
        except ImportError:
            print(f"  package          {name:<18} MISSING")
            problems += 1

    from infrastructure.autocad.executor import check_library

    missing = check_library(settings.autolisp_dir)
    print(f"  autolisp         {'all library files present' if not missing else 'MISSING FILES'}")
    for path in missing:
        print(f"    MISSING {path}")
        problems += len(missing)

    print(f"  input formats    {', '.join(supported_suffixes())}")
    print(f"  openai key       {'present' if settings.has_openai else 'NOT SET'}")
    print(f"  openai model     {settings.openai_model}"
          f"{' @ ' + settings.openai_base_url if settings.openai_base_url else ''}")
    if not settings.has_openai:
        print("                   planning requires a key; only replay works without one")
        problems += 1

    if args.ai:
        try:
            client = container.build_openai_client(settings)
            result = client.ping()
            print(f"  openai call      {'ok' if result['ok'] else 'FAILED: ' + result.get('error', '')}")
            problems += 0 if result["ok"] else 1
        except CadAutomationError as exc:
            print(f"  openai call      FAILED: {exc.message}")
            problems += 1

    if args.mcp:
        from infrastructure.mcp.client import McpStdioClient

        try:
            with McpStdioClient(startup_timeout_s=settings.mcp_startup_timeout_s) as client:
                names = client.tool_names()
            print(f"  mcp server       ok, {len(names)} tools")
            print(f"    {', '.join(sorted(names))}")
        except CadAutomationError as exc:
            print(f"  mcp server       FAILED: {exc.message}")
            problems += 1

    try:
        import win32com.client

        win32com.client.GetActiveObject(settings.autocad_progid)
        print(f"  autocad          running and reachable ({settings.autocad_progid})")

        from infrastructure.autocad.connection import AutoCadConnection

        connection = AutoCadConnection(settings.autocad_progid, settings.autocad_visible)
        state = connection.security_state(settings.autolisp_dir)
        if state.get("readable"):
            trusted = state["path_is_trusted"]
            print(f"  autocad security SECURELOAD={state['secureload']}, "
                  f"autolisp folder trusted: {'yes' if trusted else 'NO'}")
            if not trusted and state["secureload"] != 0:
                print("                   drawing will be blocked by a modal dialog;")
                print("                   run 'python main.py trust-path' to authorise it")
                problems += 1
    except Exception:
        print(f"  autocad          not running; will be started on demand "
              f"({settings.autocad_progid})")
        print("                   run this again once AutoCAD is open to check security settings")

    print()
    print(f"  {problems} problem(s) found" if problems else "  no problems found")
    print()
    return 1 if problems else 0


def cmd_trust_path(args: argparse.Namespace) -> int:
    """Explicit, confirmed authorisation to change an AutoCAD security setting."""
    from infrastructure.autocad.connection import AutoCadConnection, _trusted_entry

    settings = Settings.load()
    configure(settings.logs_dir, "trust-path", settings.log_level)
    target = settings.autolisp_dir
    connection = AutoCadConnection(settings.autocad_progid, settings.autocad_visible)

    state = connection.security_state(target)
    print()
    print("  AUTOCAD TRUSTED PATH")
    print(f"  {RULE}")
    print(f"  folder to trust  {_trusted_entry(target)}")
    print(f"  SECURELOAD       {state.get('secureload')}")
    print(f"  already trusted  {state.get('path_is_trusted')}")
    print(f"  current entries  {state.get('trusted_paths')}")
    print()
    print("  This adds ONE folder to AutoCAD's trusted locations so it will load this")
    print("  project's unsigned AutoLISP without a modal security prompt. It does not")
    print("  change SECURELOAD and does not remove any existing entry. It is a change")
    print("  to AutoCAD's security configuration on this machine.")
    print()

    if state.get("path_is_trusted"):
        print("  Already trusted; nothing to do.")
        return 0

    if not args.yes:
        try:
            if input("  Authorise this change? [y/N] ").strip().lower() not in ("y", "yes"):
                print("  not authorised; nothing changed")
                return 1
        except EOFError:
            print("  no terminal available; re-run with --yes to authorise")
            return 1

    result = connection.add_trusted_path(target, authorized=True)
    print(f"  {'added ' + result['added'] if result['changed'] else 'no change needed'}")
    print()
    return 0


def cmd_inspect_input(args: argparse.Namespace) -> int:
    settings = Settings.load()
    configure(settings.logs_dir, "inspect", settings.log_level)
    inspection = reader_for(args.input).inspect(args.input)

    print()
    print(f"  INPUT FILE  {inspection.path}")
    print(f"  {RULE}")
    print(f"  format           {inspection.format}   {inspection.size_bytes:,} bytes")
    for sheet in inspection.sheets:
        print()
        print(f"  sheet '{sheet.name}': {sheet.rows} rows x {sheet.columns} columns")
        print(f"    header row     {sheet.header_row}  (candidates {sheet.header_candidates})")
        if sheet.unit_hints:
            print(f"    unit hints     {', '.join(sheet.unit_hints)}")
        if sheet.preamble:
            print(f"    above header   {sheet.preamble[:3]}")
        print("    columns")
        for profile in sheet.column_profiles:
            if profile.inferred_type == "empty":
                continue
            span = (
                f"  [{profile.numeric_min:g} .. {profile.numeric_max:g}]"
                if profile.numeric_min is not None
                else ""
            )
            print(f"      {profile.index:>2} {str(profile.header):<22} {profile.inferred_type:<7}"
                  f" n={profile.non_empty:<5}{span}")
            print(f"         samples: {profile.sample_values[:4]}")
    print()
    print("  No schema is assumed. The AI reads this profile and decides what each")
    print("  column means; Python then extracts the values deterministically.")
    print()
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    settings = Settings.load()
    job_id = new_job_id()
    configure(settings.logs_dir, job_id, settings.log_level)

    with container.planning_session(settings) as (workflow, _mcp):
        outcome = workflow.plan(
            args.prompt,
            args.input,
            job_id=job_id,
            drawing_name=args.name,
            on_clarification=None if args.no_questions else ask_clarifications,
        )

    for warning in outcome.warnings:
        print(f"  warning: {warning}")
    print_plan(outcome.plan, outcome.validation)
    print_requirements(outcome.requirements)
    if outcome.correction_rounds:
        print(f"  the planner was asked to complete the plan "
              f"{outcome.correction_rounds} time(s)")
    if outcome.timings_ms:
        print("  timings (ms)   "
              + "  ".join(f"{k}={v}" for k, v in outcome.timings_ms.items()))
    plan_path = settings.job_dir(job_id) / "drawing_plan.json"
    print(f"  plan written to  {plan_path}")
    print(f"  execute it with: python main.py execute --plan {plan_path}")
    print()
    if not outcome.validation.passed:
        return 2
    return 0 if (outcome.requirements is None or outcome.requirements.passed) else 3


def cmd_validate(args: argparse.Namespace) -> int:
    settings = Settings.load()
    c = container.build(settings)
    plan = c.plans.load(args.plan)
    configure(settings.logs_dir, plan.job_id, settings.log_level)

    validation = c.plans.validate(plan)
    print_plan(plan, validation)
    if validation.passed:
        program = c.execution.expand(plan)
        print(f"  expansion        {len(program.primitives)} primitives, "
              f"{program.expected_entities} entities")
        print(f"  layers           {program.expected_layer_counts()}")
        requirements = c.execution.check_requirements(plan, program)
        print_requirements(requirements)
        if not requirements.passed:
            return 3
    return 0 if validation.passed else 2


def cmd_inspect_dwg(args: argparse.Namespace) -> int:
    import json

    from infrastructure.autocad.dwg_inspector import inspect_dwg

    output = Path(args.output)
    if output.suffix.lower() != ".json" or output.exists():
        print("Choose a new .json output path.")
        return 2
    result = inspect_dwg(Path(args.input), Settings.load())
    with output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
    print(f"  DWG inspection saved to {output.resolve()}")
    return 0


def cmd_inspect_region(args: argparse.Namespace) -> int:
    import json
    from infrastructure.autocad.reference_drawing import inspect_region

    output = Path(args.output)
    if output.suffix.lower() != ".json" or output.exists():
        print("Choose a new .json output path.")
        return 2
    report = inspect_region(Path(args.input), tuple(args.bounds), Settings.load())
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(f"  {len(report['inside'])} inside, {len(report['crossing'])} crossing. Evidence: {output}")
    return 0


def cmd_reproduce_reference(args: argparse.Namespace) -> int:
    import json
    from infrastructure.autocad.reference_drawing import reproduce_selection

    with Path(args.selection).open(encoding="utf-8-sig") as stream:
        selection = json.load(stream)
    output = Path(args.output)
    report_path = output.with_suffix(".verification.json")
    if output.exists() or report_path.exists():
        print("Choose a new output path.")
        return 2
    print(f"  Reproduce {len(selection['handles'])} reviewed model-space handles from "
          f"{Path(args.input).name} into {output}")
    if not args.yes and input("Approve reference reproduction? [y/N] ").strip().lower() != "y":
        return 1
    report = reproduce_selection(Path(args.input), output, selection["source_sha256"],
                                 selection["handles"], Settings.load())
    with report_path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)
    print(f"  Reference DWG: {output.resolve()}\n  Readback: {report_path.resolve()}")
    return 0


def cmd_check_pile_cap(args: argparse.Namespace) -> int:
    import json
    from pydantic import ValidationError
    from domain.exceptions import DrawingValidationError
    from domain.pile_cap import PileCapPlanInput, compose_pile_cap_plan

    try:
        source = PileCapPlanInput.model_validate_json(Path(args.input).read_bytes())
        operations = compose_pile_cap_plan(source)
    except (ValueError, OSError) as exc:
        problems = ([f"{'.'.join(map(str, item['loc']))}: {item['msg']}"
                     for item in exc.errors(include_input=False)]
                    if isinstance(exc, ValidationError) else [str(exc)])
        raise DrawingValidationError(
            "Approved pile-cap parameters are incomplete or inconsistent.",
            details={"problems": problems[:12]},
        ) from exc
    print(json.dumps({"source_revision": source.source_revision, "units": source.units,
                      "operations": [op.model_dump(mode="json") for op in operations]}, indent=2))
    return 0


def cmd_execute(args: argparse.Namespace) -> int:
    settings = Settings.load()
    c = container.build(settings)
    plan = c.plans.load(args.plan)
    configure(settings.logs_dir, plan.job_id, settings.log_level)

    validation = c.plans.validate(plan)
    approval_context = c.plans.context_hashes(plan) if validation.passed else None
    requirements = c.execution.check_requirements(plan) if validation.passed else None
    if not validation.passed or plan.requires_clarification or requirements is None or not requirements.passed:
        print_plan(plan, validation)
        print_requirements(requirements)
        return 2
    approved = True if args.yes else ask_approval(plan, validation, requirements)

    if not approved:
        c.plans.record_approval(
            plan, False, source="cli_interactive", validation=validation,
            requirements_passed=requirements.passed if requirements else None,
        )
        print("  not approved; nothing was drawn")
        return 1

    report = c.execution.execute(
        plan,
        dry_run=args.dry_run,
        grant_approval="cli_flag" if args.yes else "cli_interactive",
        approval_context=approval_context,
    )
    print_report(report)
    print_requirements(requirements)
    return 0 if report.outcome == "success" else 2


def cmd_run(args: argparse.Namespace) -> int:
    settings = Settings.load()
    job_id = new_job_id()
    configure(settings.logs_dir, job_id, settings.log_level)

    with container.planning_session(settings) as (workflow, _mcp):
        plan, report = workflow.run(
            args.prompt,
            args.input,
            job_id=job_id,
            drawing_name=args.name,
            dry_run=args.dry_run,
            approve=ask_approval,
            auto_approve=args.yes,
            on_clarification=None if args.no_questions else ask_clarifications,
        )
    args.generated_drawing = report.drawing_path
    print_report(report)
    if report.outcome == "success" and report.drawing_path and not args.dry_run:
        from domain.models import ExecutionProgram
        from infrastructure.autocad.drawing_verifier import compare_saved_model_space
        from infrastructure.autocad.dwg_inspector import inspect_dwg

        job = settings.job_dir(job_id)
        native = inspect_dwg(Path(report.drawing_path), settings)
        (job / "native_entities.json").write_text(json.dumps(native, indent=2), encoding="utf-8")
        program = ExecutionProgram.model_validate_json((job / "execution_program.json").read_bytes())
        saved = compare_saved_model_space(program, report, native, settings.geometry_tolerance_mm)
        (job / "saved_model_comparison.json").write_text(json.dumps(saved, indent=2), encoding="utf-8")
        if not saved["passed"]:
            print(f"  Saved drawing verification failed. See {job / 'saved_model_comparison.json'}")
            return 2
        if inventory := getattr(args,"review_inventory",None):
            from infrastructure.autocad.view_inventory import compare_inventory
            independent = compare_inventory(Path(inventory),native)
            evidence = job / "independent-inventory-review.json"
            evidence.write_text(json.dumps(independent,indent=2),encoding="utf-8")
            if not independent["passed"]:
                print(f"  Drawing failed reference inventory review. See {evidence}")
                args.generated_drawing = None
                return 2
        print(f"  Reopened drawing verified ({saved['entities_checked']} entities).")
        if not any(op.type == "draw_pile_cap_detail" for op in plan.operations):
            from infrastructure.autocad.outline_preview import outline_preview
            if outline_preview(native, job / "preview.svg"):
                print(f"  Preview: {job / 'preview.svg'}")
            return 0
        from hashlib import sha256
        from application.services.dataset_service import DatasetStore
        from application.services.pile_cap_input import DATASET
        from infrastructure.autocad.pile_cap_verification import read, render_preview, source_checks

        dataset = DatasetStore(settings.outputs_dir).load(job_id, DATASET)
        source_bytes = Path(dataset.source_file).read_bytes()
        current_hash = sha256(source_bytes).hexdigest()
        response = read(job / "response.json")
        proof = source_checks(json.loads(source_bytes.decode("utf-8-sig")), native, response)
        if current_hash != dataset.records[0]["sha256"]:
            proof["passed"] = False
            proof["issues"].append("Source changed after it was captured for planning.")
        (job / "pile-cap-verification.json").write_text(json.dumps(proof, indent=2), encoding="utf-8")
        if not proof["passed"]:
            print(f"  Saved pile-cap verification failed. See {job / 'pile-cap-verification.json'}")
            return 2
        preview = job / "preview.svg"
        render_preview(native, response, preview)
        from infrastructure.autocad.presentation_review import review_leaders
        review = review_leaders(native)
        review_path = job / "leader-routing-review.json"
        review_path.write_text(json.dumps(review, indent=2), encoding="utf-8")
        if not review["passed"]:
            print(f"  Drawing failed leader routing review. See {review_path}")
            args.generated_drawing = None
            return 2
        print(f"  Saved pile-cap source verification passed ({proof['entities_verified']} entities)")
        print(f"  Preview: {preview}")
    return 0 if report.outcome == "success" else 2


def cmd_project(args):
    from application.services.drawing_project import history, open_project, revise

    settings = Settings.load()
    project = open_project(settings, args.project, args.input)
    print(f"  Project {args.project}, revision {history(project)[-1]['number']}")
    if args.history:
        for entry in history(project):
            print(f"  {entry['number']}  {entry['instruction']}")
        return 0
    while True:
        instruction = args.prompt or input("  Next drawing change (Enter to finish): ").strip()
        if not instruction:
            return 0
        try:
            drawing = revise(settings, project, instruction, args.yes)
        except CadAutomationError as exc:
            if args.prompt:
                raise
            print(f"  {exc.message}")
            continue
        if drawing:
            print(f"  Verified revision: {drawing}")
        if args.prompt:
            return 0


def cmd_interactive(args: argparse.Namespace) -> int:
    """The double-clickable workflow: ask for a file and a description."""
    settings = Settings.load()
    print()
    print("  AI AutoCAD Assistant")
    print(f"  {RULE}")

    available = sorted(
        p.name for p in settings.inputs_dir.glob("*") if p.suffix.lower() in supported_suffixes()
    )
    if available:
        print(f"  files in inputs/: {', '.join(available)}")

    try:
        print("  1 Create project   2 Continue project   3 Open existing DWG   4 Revision history   5 Exit")
        choice = input("  Choose an option, or enter input file paths: ").strip()
        if choice == "5":
            return 0
        project_name = None
        if choice in {"1","2","3","4"}:
            project_name = input("  Project name: ").strip()
            if choice != "1":
                return cmd_project(argparse.Namespace(project=project_name, prompt=None, yes=False,
                    history=choice=="4", input=input("  Existing DWG path: ").strip().strip('"') if choice=="3" else None))
            from application.services.drawing_project import project_path, history
            if history(project_path(settings, project_name)):
                print("  A project with that name already exists.")
                return 1
        raw = input("  Input file paths (separate paths with |): ").strip() if choice=="1" else choice
        prompt = input("\n  Describe your drawing requirements:\n  > ").strip()
    except EOFError:
        print("  no terminal available")
        return 1

    if not raw or not prompt:
        print("  both an input file and a description are required")
        return 1

    paths = []
    for entry in raw.split("|"):
        name = entry.strip().strip('"')
        path = Path(name)
        if not path.is_file():
            path = settings.inputs_dir / name
        if not path.is_file():
            print(f"  file not found: {name}")
            return 1
        paths.append(str(path))

    args.input = paths
    args.prompt = prompt
    args.name = None
    args.dry_run = False
    args.yes = False
    args.no_questions = False
    status = cmd_run(args)
    if status == 0 and project_name:
        return cmd_project(argparse.Namespace(project=project_name, input=args.generated_drawing,
                           prompt=None, yes=False, history=False))
    return status


def cmd_mcp(args: argparse.Namespace) -> int:
    from interfaces.mcp.server import main as mcp_main

    mcp_main()
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    settings = Settings.load()
    job_dir = settings.outputs_dir / args.job_id
    if not job_dir.is_dir():
        print(f"  no such job: {args.job_id}")
        return 1
    print()
    print(f"  JOB  {args.job_id}")
    print(f"  {RULE}")
    for path in sorted(job_dir.rglob("*")):
        if path.is_file():
            print(f"    {path.relative_to(job_dir)}  ({path.stat().st_size:,} bytes)")
    report_path = job_dir / "execution_report.json"
    if report_path.is_file():
        print_report(ExecutionReport.model_validate(json.loads(report_path.read_text("utf-8"))))
    return 0


# --------------------------------------------------------------------------- #
# parser
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autocad-ai",
        description="AI-driven AutoCAD drawing automation (POC).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_doctor = sub.add_parser("doctor", help="check the environment")
    p_doctor.add_argument("--ai", action="store_true", help="also make a live OpenAI call")
    p_doctor.add_argument("--mcp", action="store_true", help="also start the MCP server")
    p_doctor.set_defaults(func=cmd_doctor)

    p_trust = sub.add_parser(
        "trust-path", help="authorise AutoCAD to load this project's AutoLISP"
    )
    p_trust.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    p_trust.set_defaults(func=cmd_trust_path)

    p_inspect = sub.add_parser("inspect-input", help="show what is in an input file")
    p_inspect.add_argument("--input", required=True)
    p_inspect.set_defaults(func=cmd_inspect_input)

    def add_request_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--input", required=True, nargs="+", help="one or more input files")
        p.add_argument("--prompt", required=True, help="what to draw, in plain language")
        p.add_argument("--name", help="override the drawing name")
        p.add_argument("--no-questions", action="store_true",
                       help="fail instead of asking for missing information")

    p_plan = sub.add_parser("plan", help="plan with the AI; draws nothing")
    add_request_args(p_plan)
    p_plan.set_defaults(func=cmd_plan)

    p_run = sub.add_parser("run", help="plan, approve and draw")
    add_request_args(p_run)
    p_run.add_argument("--dry-run", action="store_true", help="do not open AutoCAD")
    p_run.add_argument("--yes", action="store_true", help="skip the approval prompt")
    p_run.add_argument("--review-inventory", help="Independent model-space annotation and dimension requirements")
    p_run.set_defaults(func=cmd_run)

    project = sub.add_parser("project", help="open or resume an existing drawing project")
    project.add_argument("project")
    project.add_argument("--input", help="initial source DWG for a new project")
    project.add_argument("--prompt", help="one follow-up instruction; omit for conversation")
    project.add_argument("--history", action="store_true")
    project.add_argument("--yes", action="store_true")
    project.set_defaults(func=cmd_project)

    p_validate = sub.add_parser("validate", help="validate a saved plan; no AI, no AutoCAD")
    p_validate.add_argument("--plan", required=True)
    p_validate.set_defaults(func=cmd_validate)

    p_inspect = sub.add_parser("inspect-dwg", help="export native DWG entities read-only")
    p_inspect.add_argument("--input", required=True)
    p_inspect.add_argument("--output", required=True)
    p_inspect.set_defaults(func=cmd_inspect_dwg)

    p_region = sub.add_parser("inspect-region", help="index native entities near a WCS model-space region")
    p_region.add_argument("--input", required=True)
    p_region.add_argument("--bounds", type=float, nargs=4, required=True,
                          metavar=("XMIN", "YMIN", "XMAX", "YMAX"))
    p_region.add_argument("--output", required=True)
    p_region.set_defaults(func=cmd_inspect_region)

    p_reference = sub.add_parser("reproduce-reference", help="copy and verify an exact native handle selection")
    p_reference.add_argument("--input", required=True)
    p_reference.add_argument("--selection", required=True, help="Reviewed JSON with source_sha256 and handles")
    p_reference.add_argument("--output", required=True)
    p_reference.add_argument("--yes", action="store_true", help="Approve the selected native copy")
    p_reference.set_defaults(func=cmd_reproduce_reference)

    p_pile_cap = sub.add_parser("check-pile-cap", help="validate approved inputs and preview plan operations")
    p_pile_cap.add_argument("--input", required=True)
    p_pile_cap.set_defaults(func=cmd_check_pile_cap)

    p_execute = sub.add_parser("execute", help="replay a saved plan; no AI")
    p_execute.add_argument("--plan", required=True)
    p_execute.add_argument("--dry-run", action="store_true")
    p_execute.add_argument("--yes", action="store_true", help="skip the approval prompt")
    p_execute.set_defaults(func=cmd_execute)

    p_show = sub.add_parser("show", help="list a job's artefacts and print its report")
    p_show.add_argument("job_id")
    p_show.set_defaults(func=cmd_show)

    sub.add_parser("interactive", help="prompt for a file and a description").set_defaults(
        func=cmd_interactive
    )
    sub.add_parser("mcp", help="run the MCP server on stdio").set_defaults(func=cmd_mcp)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except CadAutomationError as exc:
        print()
        print(f"  [{exc.code}] {exc.message}", file=sys.stderr)
        for key, value in exc.details.items():
            if isinstance(value, list):
                print(f"    {key}:", file=sys.stderr)
                for item in value[:20]:
                    print(f"      - {item}", file=sys.stderr)
            else:
                print(f"    {key}: {value}", file=sys.stderr)
        print(f"  failing layer: {exc.layer}", file=sys.stderr)
        print()
        return 1
    except KeyboardInterrupt:
        print("\n  cancelled", file=sys.stderr)
        return 130
