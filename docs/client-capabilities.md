# Client CAD capabilities and verification

## Sample inventory

The input pack contains 29 JSON files and matching prompts. The reference
manifest maps 22 drawing views to PNG crops and PDF pages. The JSON contains
the PDF vector paths in paper points, selected legible dimensions and
whole-member SDI schedule records. The original client DWG, PDFs, XLS and SDI
files were unavailable in the repository during this first pass. A later review
located matching DWG and XLS files in Downloads. See [sample acceptance](sample-acceptance.md).
Only the PC2 client sample was run
in this verification pass.

| Client samples | Required entities and operations | Supported building blocks | Missing functionality | Missing engineering input |
| --- | --- | --- | --- | --- |
| Seven schedules, PC1 through PC7 | Ordered rows, eight source fields, ruled grid, headings and review labels. Python calculates label and line positions. | Data-driven table, text, lines, layers, text bounds and cell-level verification | Shape sketches are outside the schedule prompt | Eight display fields are present in the schedule JSONs |
| Keyplan | Pile-cap boundaries, repeated grid axes, member references and dimensions | Layered polylines, lines, circles, single-line text and linear dimensions | Native block placement, reference-grid generation and drawing composition as required by the original | Verified model-space coordinates, grid and member positions, and native definitions |
| Four plans, PC2 through PC5 | Concrete outline, piles and columns, repeated and localized reinforcement, bar labels and dimensions | Basic geometry, data-driven rectangles and circles, coordinate transforms and text | Reinforcement placement and bend conventions, block insertion and native detailing | Model-space anchors, pile and column positions, view-specific marks, extents, bends, cover and local dimensions |
| Seven sections, PC1 through PC7 | Section outline, horizontal and vertical dimensions, cover, reinforcement, callouts and material indications as applicable | Basic outlines, text and linear dimensions | Reinforcement section detailing, leader and hatch generation, symbols and blocks | Section-specific assignment, levels, cover, dimensions, bends and concrete/bar locations |
| Ten reinforcement layer and detail views, PC1, PC6 and PC7 | Top/bottom runs, additional and side-face bars, match-lines, distinct local extents, and labels | Basic polylines/arcs, repeated placement coordinates for supplied patterns, lines, text and dimensions | Validated reinforcement shape library, view-scoped distribution, match-line and annotation conventions | Exact per-view bar assignments, spacing and extents, placement coordinates, native block definitions and verified continuation boundaries |

The 22 view inputs explicitly report missing exact model-space coordinates and
bar placement, verified view-specific assignments and local dimensions, and
native DWG entities and blocks. Paper coordinates and whole-member quantities
cannot establish those values. Native extraction can provide geometry and
entity identity once the original is available. Confirm the engineering
meaning of entities and the mapping to views with the client.

## Root cause

The older vocabulary offered `add_texts_from_data`, which reads source X/Y
fields for every text entity. The PC2 schedule has eight business fields and
no placement coordinates. The 24-operation attempt invented coordinate fields
and retained 15 errors after revision. The explicit-cell attempt produced
86 authored operations after a schema rejection and still failed requirement
verification. The table contract moves layout arithmetic and source-value
copying into the deterministic domain layer.

## Table contract

`draw_table_from_data` is registered in `domain/models/operations.py`. Use
`get_supported_operations(operation="draw_table_from_data")` for its full
schema. The contract takes a dataset, lower-left model-space origin, ordered
field and heading pairs, column widths and alignment, row and header height,
text height and padding, border flags, layers and optional title/subtitle.
`heading_width_factor` sets an explicit horizontal scale where a heading
needs to fit a fixed-width column. Missing nullable values leave empty
cells, and coverage reports their count. Source identifiers are mapped to
text to retain leading zeros.

`domain/tables.py` computes layout and estimates text fit. The expander
emits individual `draw_line` and `add_text` primitives, with dataset,
source file, sheet, source row, field and calculated placement in the trace.
The requirement verifier compares the entire table against source-derived
placements, including positions, text, borders and duplicate or missing
entities. A requirement's `table` rule independently captures the expected
dataset, ordered fields, headings, labels and layout dimensions. State requested
subsets explicitly in that rule. AutoCAD checks real text bounds and
compares entity geometry and text to the expanded program by handle.

## Dataset transformations

The planning-only MCP tool `transform_normalized_data` creates a new
job-scoped dataset from a registered sequence. Its schema is discoverable
through MCP tool discovery.

| Transform | Behavior |
| --- | --- |
| `select` | Copies fields in the requested order |
| `sort`, `group` | Stable ascending order by the supplied keys, with equal keys contiguous |
| `filter` | Registered equality or numeric/text ordering comparison to a literal |
| `distinct` | Keeps the first record for each field tuple |
| `index` | Adds a deterministic row index |
| `grid` | Computes repeated presentation X/Y positions from origins, steps and column count |
| `calculate` | Adds, subtracts, multiplies or divides a numeric field by a finite literal |
| `cast` | Re-reads a field as a number or as text, in place or into a new field. A value that cannot be read as a number is an error naming the source row, never a default. Closes the key/value metadata gap: a mixed column normalises as text, and after filtering to the numeric keys the value can be used as a dimension |

Normalization also retains per-field unit scale and can preserve blank cells
via `nullable`. Transformations retain source file, sheet, row IDs,
excluded rows, steps and explicit presentation field names. Original field
names and values remain available in the source dataset. Table layout
positions are presentation geometry. Aggregates, cross-dataset joins and
arbitrary expressions are outside the transformation vocabulary.

## Validation and approval

Submission checks reject missing datasets and fields before accepting an AI
draft. Saved-plan validation checks schema, field types, layers, table
extent and entity limits. MCP validation returns expansion and requirement
feedback. Repeated rejected submissions and nonconverging requirement
corrections stop within their budgets.

The execution service rechecks requirements before CAD mutation. Semantic
review can resolve a requirement left open by deterministic verification.
Deterministic failures block execution. Approvals bind the plan, normalized
data, actual execution program and standards version and contents. Renew
approvals issued before full binding. CAD verification failures save any
produced DWG in the job's `unverified/` folder. Inspect `validation_report.json`,
`requirement_report.json`, `execution_program.json` and `execution_report.json`
for the evidence chain.

## Read-only native DWG export

```powershell
python main.py inspect-dwg --input path/to/client.dwg --output path/to/new-export.json
```

The command uses desktop AutoCAD's read-only DWG open mode and closes the
document with saving disabled. Close the source DWG before starting an
inspection. It records model and paper space, drawing
units, layers, layouts, internal block definitions and external-reference
names. Entities retain handles, AutoCAD types and layers. Supported
properties cover lines, polylines and bulges, circles, arcs, single-line
and multiline text, dimensions, block references and attributes, and hatch
pattern properties. Exports list unsupported types and unreadable properties.
Hatch boundary reconstruction, Xref expansion and proxy entities still
require further inspection support. The read-only mode follows Autodesk's
[ActiveX Open documentation](https://help.autodesk.com/cloudhelp/2024/ENU/AutoCAD-ActiveX-Reference/files/GUID-9ED7A548-7978-4BFD-8462-E2FA747E8880.htm).

## Verification evidence

- PC2 used one table operation and three layer operations. AutoCAD created
  19 lines and 74 text entities. A separate read-only export of the saved
  DWG matched all 64 source values, eight headings, both labels, the
  requested line coordinates and all 72 heading and cell text bounds.
  The DWG checksum was identical before and after inspection.
- A timed PC2 plan build took 2.92 s wall time including Python startup.
  Final execution service time was 7.06 s. The deterministic run used zero AI
  calls, zero tokens and $0 API cost. The prior 86-operation attempt
  logged 59,560 input and 11,624 output tokens up to plan acceptance.
- The legacy smoke checks used the original synthetic inputs for
  column layout, mounting plate and equipment layout. These are
  regression checks of source normalization, expansion and CAD readback.
  AutoCAD verified 40, 8 and 14 entities respectively.
- Run `python tools/regression_check.py` for offline regression coverage.
  Add `--pc2-job outputs/JOB-ID` to also verify that job's
  `native_entities.json` export against the PC2 source and requested layout.
  Desktop AutoCAD validation and engineering signoff are separate steps.

## Changed components

| Component | Main files |
| --- | --- |
| Table operation and execution | `domain/models/operations.py`, `domain/tables.py`, `domain/operations/expander.py`, `autolisp/core/annotations.lsp`, `autolisp/core/runner.lsp` |
| Source mappings and transforms | `domain/models/input.py`, `domain/transformations.py`, `domain/validators/input.py`, `infrastructure/files/normalizer.py` |
| Planning, validation and MCP | `infrastructure/ai/drawing_planner.py`, `infrastructure/ai/tool_orchestrator.py`, `infrastructure/ai/prompts.py`, `interfaces/mcp/tools/`, `domain/validators/plan.py`, `domain/validators/requirements.py` |
| Approval and CAD readback | `application/services/plan_service.py`, `application/services/execution_service.py`, `application/workflows/drawing_workflow.py`, `infrastructure/autocad/adapter.py`, `infrastructure/autocad/drawing_verifier.py` |
| Native export and verification tools | `interfaces/cli/app.py`, `infrastructure/autocad/connection.py`, `infrastructure/autocad/dwg_inspector.py`, `tools/build_schedule_plan.py`, `tools/regression_check.py` |
