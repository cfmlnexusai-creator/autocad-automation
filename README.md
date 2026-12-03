# AutoCAD AI — AI-first CAD automation

**Status: proof of concept.** The PC2 client schedule and three synthetic
regressions have been verified in desktop AutoCAD. Client reinforcement
geometry, deployment concurrency and licensing still need validation. Before
any production use, see the [client capability matrix and developer notes](docs/client-capabilities.md),
[Known limitations and production risks](#known-limitations-and-production-risks)
and the [Mandatory production backlog](#mandatory-production-backlog).

A user supplies **input files and a plain-language instruction**. OpenAI inspects
the files through MCP tools, works out what should be drawn, and composes a
structured drawing plan from a generic CAD vocabulary. Python validates the plan,
checks it against the stated requirements, expands it, and AutoLISP draws it.
Every entity is then read back out of the drawing and compared with the plan.

There is no per-drawing-type Python. The same engine produced a structural column
layout, a machined plate and a plant-room equipment layout.

**This does not mean arbitrary drawings are supported.** The engine draws what
can be composed from its current operation set: lines, polylines, rectangles,
circles, arcs, text, linear dimensions and data-driven tables, on layers. A request needing anything
outside that set (block insertion, hatching, splines, leaders, xrefs, 3D, paper
space and title blocks) cannot be planned until the capability is built, and the
planner is instructed to refuse rather than approximate. Whether the client's
real drawing catalogue is reachable from this vocabulary is precisely what the
next milestone has to establish.

```
 prompt + input files
        │
        ▼
 input validation ─────────────────────────────── domain/validators
        │
        ▼
 AI PLANNER  ⇄  MCP server (stdio, 20 tools)  ──── infrastructure/ai + mcp
        │        inspect_workbook / inspect_sheet / read_sheet_range
        │        get_normalized_data          ← AI maps the client's columns
        │        get_supported_operations     ← AI discovers the CAD vocabulary
        │        calculate_*                  ← arithmetic done in Python
        │        validate_drawing_plan        ← AI checks itself
        ▼
 DrawingPlan: requirements + operations ──────── domain/models/plan.py
        │
        ▼
 plan validation ─ 13 checks ─────────────────── domain/validators/plan.py
        │   fails → one AI revision round
        ▼
 requirement completeness ────────────────────── domain/validators/requirements.py
        │   incomplete → bounded AI correction rounds
        ▼
 user approval for plan, data, program and standards ─ interfaces/cli
        │
        ▼
 expansion → ExecutionProgram of primitives ──── domain/operations/expander.py
        │   *_from_data unrolled here, from the client's own values
        ▼
 AutoLISP via one COM SendCommand ────────────── autolisp/
        │
        ▼
 verification: every entity read back and compared
        │
        ▼
 DWG + plan + requirements + validation + approval + trace + report
```

---

## Installation

### Requirements

| | |
| --- | --- |
| OS | Windows (AutoCAD COM automation is Windows-only) |
| AutoCAD | Desktop AutoCAD, run at least once so its COM server is registered. Developed against AutoCAD 2024. |
| Python | 3.11 or newer. Developed on 3.13.3. |
| OpenAI | An API key. Planning requires it; see [OpenAI is required](#openai-is-required-and-is-not-a-fallback). |

### Steps

```bash
git clone <your-repo-url> autocad-ai
```

```bash
cd autocad-ai
```

Create a virtual environment (optional but recommended — `start.bat` picks up
`.venv` automatically if present):

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate
```

Install the exact dependency set the POC was verified against:

```bash
pip install -r requirements.txt
```

Or install from the looser ranges in `pyproject.toml`:

```bash
pip install -e .
```

Create your configuration from the template and add your key:

```bash
copy .env.example .env
```

Edit `.env` and set `OPENAI_API_KEY`. **Never commit `.env`** — it is in
`.gitignore`, and only `.env.example` belongs in the repository.

### Verify the installation

```bash
python main.py doctor --ai --mcp
```

This checks Python packages, the AutoLISP library, the API key, a live OpenAI
call, the MCP server and its tools, and AutoCAD's connectivity and security
settings. It should end with `no problems found`.

### One-time AutoCAD authorisation

AutoCAD's `SECURELOAD` setting shows a **modal** "Security — Unsigned Executable
File" dialog before loading unsigned AutoLISP from an untrusted folder. A modal
dialog blocks all COM, so an unattended job does not fail — it waits for someone
to click. During development this turned a 3-second drawing into a 390-second one.

Authorise the one folder that needs it:

```bash
python main.py trust-path
```

It shows the current settings and asks before changing anything, adds a single
entry, and never touches `SECURELOAD`. Declining is fine — add
`<project>\autolisp\...` to *Options → Files → Trusted Locations* yourself
instead. `doctor` reports the state either way, and a job that would hit the
dialog is refused up front with an explanation rather than hanging.

---

## Running a drawing

### Interactive (the double-clickable workflow)

Double-click `start.bat`, or:

```bash
start.bat
```

```
  AI AutoCAD Assistant
  ----------------------------------------------------------------------
  files in inputs/: poc1_column_schedule.xlsx, poc2_mechanical_plate.json, ...

  Enter input file path:
  > poc1_column_schedule.xlsx

  Describe your drawing requirements:
  > Draw the ground floor column layout with grid lines, tags and dimensions

  [inspects the file, plans, validates, checks requirements]

  Approve this plan and draw it in AutoCAD? [y/N] y
```

A bare filename is resolved against `inputs/`. The plan, the requirement
completeness report and any warnings are shown before you are asked to approve.

`start.bat` also takes shortcuts and passes anything else through to `main.py`:

```bash
start.bat doctor
```

```bash
start.bat demo
```

### Command line

```bash
python main.py run --input inputs/poc1_column_schedule.xlsx --prompt "Draw the ground floor column layout with grid lines, column tags and overall dimensions"
```

### All commands

| Command | AI? | AutoCAD? | What it does |
| --- | --- | --- | --- |
| `doctor [--ai] [--mcp]` | optional | reads only | packages, AutoLISP library, key, MCP tools, AutoCAD security state |
| `trust-path [--yes]` | no | writes one setting | authorise AutoCAD to load this project's AutoLISP |
| `inspect-input --input F` | no | no | what the engine sees in a file: sheets, headers, column profiles, unit hints |
| `plan --input F --prompt P` | **yes** | no | compose, validate and requirement-check a plan; draws nothing |
| `run --input F --prompt P` | **yes** | yes | plan, approve, draw, verify |
| `validate --plan J` | no | no | re-validate, expand and requirement-check a saved plan |
| `execute --plan J` | no | yes | replay an approved plan |
| `show JOB-ID` | no | no | list a job's artefacts and print its report |
| `interactive` | **yes** | yes | prompt for a file and a description |
| `mcp` | no | no | run the MCP server on stdio for any MCP client |

Shared flags: `--dry-run` (everything except AutoCAD), `--yes` (skip the approval
prompt), `--no-questions` (fail instead of asking for missing information),
`--name` (override the drawing name).

Exit codes: `0` success · `1` error or not approved · `2` validation failed ·
`3` requirements incomplete · `130` cancelled.

---

## OpenAI is required, and is not a fallback

Planning a drawing from a prompt **requires** OpenAI. If the key is missing, the
provider fails, or the model's output does not satisfy the plan contract, the job
stops with a specific error. There is no keyword-matching planner that quietly
produces a different drawing instead.

Four things work without the AI, and they are operational utilities rather than
alternative planners: `doctor`, `inspect-input`, `validate`, and `execute` of an
already-approved plan.

### What the AI decides

Everything about *what the drawing contains*: which operations, in what order, on
which layers, at what sizes, with which annotation — composed per request from the
vocabulary in `domain/models/operations.py`. It also decides *what the client's
data means*: given a column profile it chooses the mapping from the file's own
headers to normalised fields, including a unit scale. In POC 3 it worked out that
`Easting (m)` was an X coordinate in metres and applied `scale: 1000.0` unprompted.

### What the AI is structurally prevented from doing

- **Transcribing coordinates.** Geometry that lives in a file is drawn with
  `*_from_data` operations: the plan names a dataset and its fields, and Python
  expands it row by row from the client's values, so the model never handles
  those numbers. It does choose *which* column means what, and a wrong mapping
  turns correct data into a wrong drawing. Mappings are recorded and reported,
  not verified against intent — see the backlog item on source provenance.
- **Doing load-bearing arithmetic.** The `calculate_*` MCP tools do it.
- **Inventing dimensions.** It must set `requires_clarification` and ask.
- **Running code.** It emits data. No AI-authored AutoLISP or Python is ever executed.
- **Touching a drawing while planning.** Only `PLANNING_SAFE_TOOLS` are offered.
- **Approving its own plan.** It cannot reach any tool that writes an approval.

---

## MCP tools

The server is an independent integration layer: it shares the application
services with the CLI and owns no business logic. Start it for any MCP client with
`python main.py mcp` (stdio), or register it:

```json
{
  "mcpServers": {
    "autocad-ai": {
      "command": "python",
      "args": ["D:/claude/poc/autocad/main.py", "mcp"]
    }
  }
}
```

**Access classes.** `planning` tools are offered to the AI planner; they are
read-only or produce in-memory proposals. `read-only` tools are available to
other MCP clients but not the planner. `mutates` tools change a drawing and are
never offered to the planner.

### Input inspection

| Tool | Access | Purpose |
| --- | --- | --- |
| `list_input_files` | planning | List files in `inputs/` with sizes and formats. |
| `inspect_workbook(path)` | planning | Sheets, sizes, likely header rows, merged cells, unit hints. Works for .xlsx/.csv/.json. |
| `inspect_sheet(path, sheet)` | planning | Per-column profile: header, inferred type, value range, samples, and the metadata above the header. |
| `read_sheet_range(path, sheet, start_row, end_row, max_columns)` | planning | Raw cells from a small row range, for resolving ambiguity only. Capped at 200 rows × 40 columns. |
| `get_normalized_data(job_id, name, path, sheet, header_row, fields, units, max_rows)` | planning | Extract a named dataset using a caller-chosen column mapping. Python reads the values; the mapping decides their meaning. Records skip reasons, duplicate identifiers and unit conversions. |

### Geometry calculation

| Tool | Access | Purpose |
| --- | --- | --- |
| `calculate_distance(point_a, point_b)` | planning | Straight-line distance. |
| `calculate_midpoint(point_a, point_b)` | planning | Midpoint of two points. |
| `calculate_offset(point, dx, dy \| line_start, line_end, distance)` | planning | Offset a point, or offset a line perpendicularly. |
| `calculate_intersection(line_a_start, line_a_end, line_b_start, line_b_end)` | planning | Intersection of two infinite lines, or null if parallel. |
| `calculate_rectangle_vertices(width, height, center \| corner)` | planning | Four corners, counter-clockwise from the lower left. |
| `calculate_grid_positions(start, count, spacing \| spacings \| from_values, tolerance)` | planning | Axis positions from equal bays, explicit bays, or clustered from existing coordinates. Returns grid labels too. |
| `calculate_bounding_box(points)` | planning | Extent, width, height and centre of a point set. |

### Planning

| Tool | Access | Purpose |
| --- | --- | --- |
| `get_supported_operations(operation=None)` | planning | The CAD vocabulary: compact field summaries, or the full JSON schema for one operation. Also lists what is *not* implemented. |
| `get_drawing_standards()` | planning | Units, text-height limits and guidance, suggested layer names and colours, coordinate limits. |
| `validate_drawing_plan(job_id, plan)` | planning | Run the real validator on a draft and return the issues, plus how many entities it would create. |

### Drawing inspection and execution

| Tool | Access | Purpose |
| --- | --- | --- |
| `get_drawing_info(job_id)` | read-only | Status, entity count, layers, timings and DWG path of a produced drawing. |
| `list_layers(job_id)` | read-only | Layers with entity counts. |
| `get_entities(job_id, layer=None, limit=50)` | read-only | Entities with handles and the geometry actually read back from AutoCAD. |
| `execute_drawing_plan(plan_path, dry_run=False)` | **mutates** | Execute a plan a person has already approved. **There is no `approve` argument** — see [Approval security](#approval-security). |

---

## AutoLISP capabilities

The library lives in `autolisp/` and is loaded once per AutoCAD session. It knows
nothing about Python, OpenAI or MCP: it reads a request file of s-expressions and
writes a JSON response. One request carries a whole drawing, so an N-entity
drawing costs one COM round trip.

```
autolisp/
  loader.lsp                 loads the library in dependency order
  core/
    runner.lsp               ai:run-file — the single entry point Python calls
    layers.lsp               layer creation, linetype loading, entity counting
    entities.lsp             line, polyline, rectangle, circle, arc
    annotations.lsp          text
    dimensions.lsp           linear and aligned dimensions
  utilities/
    coordinates.lsp          point coercion, degree/radian conversion
    validation.lsp           argument checks; the ERR: return convention
    error_handler.lsp        system variable save/restore
    json.lsp                 JSON output helpers and entity echoes
  _run/                      generated driver files (git-ignored)
```

### Drawing functions

| Function | Creates | Echoes back |
| --- | --- | --- |
| `ai:create-layer (name color linetype)` | LAYER | nothing (no entity) |
| `ai:draw-line (p1 p2 lay)` | LINE | start, end |
| `ai:draw-polyline (pts lay closed)` | LWPOLYLINE | every vertex, closed flag |
| `ai:draw-rectangle (pts lay)` | LWPOLYLINE (closed, 4 corners) | every vertex, closed flag |
| `ai:draw-circle (center radius lay)` | CIRCLE | centre, radius |
| `ai:draw-arc (center radius start-deg end-deg lay)` | ARC | centre, radius, start/end angle in degrees |
| `ai:add-text (pt txt height rotation justify lay)` | TEXT | position, text, height, rotation |
| `ai:add-dimension (kind p1 p2 dimpt height lay)` | DIMENSION | extension line origins, definition point, kind |

**Conventions.** Every drawing function returns a list of entity echoes on
success, or a string beginning with `ERR:` on failure — no exceptions, so one bad
operation never aborts a batch. Entities are created with `entmake` and then read
back with `entget`, so the echo reports what AutoCAD actually stored rather than
what was requested. Angles are degrees at the interface and radians in the DXF.
The only `command` call in the library is `DIMLINEAR`/`DIMALIGNED`, because
`entmake` of a DIMENSION is not reliable; the current layer and dimension
variables are saved and restored around it.

### Support functions

`ai:count-on-layer`, `ai:count-all`, `ai:list-layers` (verification);
`ai:ensure-linetype` (loads a linetype on demand, falling back to Continuous —
an unloaded linetype otherwise makes the whole LAYER `entmake` fail; this
substitution is currently silent, which backlog item 7 must change);
`ai:save-state` / `ai:restore-state` (system variables); `ai:p2`, `ai:p3`,
`ai:deg->rad`, `ai:rad->deg`, `ai:all-10`; `ai:esc`, `ai:q`, `ai:num`, `ai:jpt`,
`ai:jpts`, `ai:echo` (JSON output); `ai:err`, `ai:point-p`, `ai:positive-p`,
`ai:check-layer` (validation).

### Running a request by hand inside AutoCAD

`C:AICADRUN` prompts for a `request.lsp` and writes `<file>.response.json` beside
it — useful for exercising the library without Python.

### Not implemented

`insert_block` and `set_entity_properties` are in the capability registry but not
implemented. `get_supported_operations` says so explicitly rather than letting the
model assume they work.

---

## Adding a new CAD operation

Three edits plus a registry entry. Nothing in the orchestrator, workflow,
executor or MCP server changes, and the AI discovers the new capability
automatically through `get_supported_operations`.

Note what that does and does not claim. Composing the *existing* shapes into an
unfamiliar drawing needs no code at all; adding a new *shape* is cheap. A drawing
that requires a CAD feature absent from the list above still needs that feature
built first.

Worked example: adding an **ellipse**.

**1. Declare the operation** in `domain/models/operations.py`:

```python
class DrawEllipse(BaseOperation):
    type: Literal["draw_ellipse"]
    layer: str
    center: Point
    major_axis: float = Field(gt=0)
    minor_axis: float = Field(gt=0)
    rotation: float = 0.0
```

Add it to the `Operation` union and to `OPERATION_TYPES`. If its geometry can
come from a dataset, add a `DrawEllipsesFromData` variant and list it in
`DATA_DRIVEN_OPERATIONS` too.

**2. Register the primitive** in `domain/models/program.py`: add `"draw_ellipse"`
to `PrimitiveKind`, `ENTITIES_PER_PRIMITIVE` (how many entities it creates) and
`EXPECTED_ENTITY_TYPE` (the DXF type verification should find — `"ELLIPSE"`).

**3. Expand it** in `domain/operations/expander.py` — one `elif` branch that
emits a primitive with explicit numbers. For a `*_from_data` variant, loop the
dataset records, read values with `_num(...)`, and pass a `derivation` dict so
every coordinate stays traceable to a source cell.

**4. Implement it in AutoLISP.** Add `ai:draw-ellipse` to
`autolisp/core/entities.lsp`, following the existing pattern: validate the
layer and arguments, `entmake`, then `entget` the result and echo the real
geometry. Add a branch to the `cond` in `autolisp/core/runner.lsp`.

**5. Verify it** — add an `elif kind == "draw_ellipse":` branch to
`_compare_geometry` in `infrastructure/autocad/drawing_verifier.py` comparing the
echoed geometry with the primitive's parameters. Without this the entity is
created but its geometry is never checked.

**Then confirm the loop is closed:**

```bash
python main.py doctor --mcp
```

```bash
python main.py validate --plan <a plan using the new operation>
```

`get_supported_operations` will already be listing it. Keep the operation generic
— a shape, not a drawing type. "Ellipse" belongs here; "stair core" does not.

---

## Investigating and replaying a failed job

Every job writes a self-contained directory. Nothing needs to be re-run with the
AI to understand what happened.

```bash
python main.py show JOB-20261202-102956-3f0d
```

### What is in `outputs/<JOB-ID>/`

| File | Answers |
| --- | --- |
| `user_requirements.json` | what was asked, which files, which versions were in force |
| `input_snapshot.json` | which files were read, their size and modification time |
| `datasets/*.json` | the normalised data, with the source row on every record, skip reasons, duplicates and unit conversions |
| `ai_tool_trace.json` | every tool call with arguments, result, duration; tokens, cached tokens, API calls, cost |
| `drawing_plan.json` | the plan, its hash, the requirements, the model and prompt version |
| `validation_report.json` | all 13 checks, with errors and warnings |
| `requirement_report.json` | per-requirement verdict, expected vs actual counts, method, evidence |
| `approval.json` | approver, timestamp, source and hashes of the plan, datasets, program and standards |
| `execution_program.json` | the expanded primitives, each with its derivation |
| `request.lsp` | exactly what AutoLISP was given |
| `response.json` | exactly what AutoLISP reported, per entity |
| `execution_report.json` | status, separated outcomes, verification, stage timings |
| `*.dwg` | the verified drawing. Outputs with CAD verification failures are saved under `unverified/` |

Plus `logs/<JOB-ID>.log` — one JSON object per line.

### Working out which stage failed

Read `execution_report.json`'s separated outcomes, in this order:

1. **`plan_valid: false`** → `validation_report.json` names the failing check and
   operation. The plan never reached AutoCAD.
2. **`requirements_passed: false`** → `requirement_report.json` shows which
   requirement, with expected vs actual counts. The drawing is incomplete, not wrong.
3. **`cad_verified: false`** → `verification` in the report lists layer, type and
   geometry mismatches per operation. Cross-reference the operation id in
   `request.lsp` (what was asked) against `response.json` (what was created).
4. **`uncertain_completion: true`** → a command was sent and never confirmed. See below.
5. **`error`** → the error's `code` names the failing layer.

For a geometry question, the trail is: entity handle in `response.json` →
operation id → the same id in `execution_program.json` → its `derivation` block →
source file, sheet and row.

### Replaying

A saved plan replays with no AI involvement at all:

```bash
python main.py validate --plan outputs/JOB-ID/drawing_plan.json
```

```bash
python main.py execute --plan outputs/JOB-ID/drawing_plan.json
```

Replay enforces validation, mandatory requirements and approval. Changes to the
plan, normalized datasets, expanded program or drawing standards require
renewed approval. Older approval files missing any of these bindings also
require renewal. `--dry-run` exercises expansion without AutoCAD and reports
`cad_verified: false`.

### Schedules and read-only DWG inspection

```powershell
python tools/build_schedule_plan.py --input sample-inputs/inputs/pc2_bar_schedule.json
python main.py validate --plan outputs/JOB-ID/drawing_plan.json
python main.py execute --plan outputs/JOB-ID/drawing_plan.json
python main.py inspect-dwg --input path/to/source.dwg --output path/to/native-entities.json
python tools/regression_check.py
```

The schedule helper uses one `draw_table_from_data` operation. The generic
operation expands an ordered field list into individual lines and text at
calculated positions. The read-only inspection command exports model and paper
space, layers, block definitions and supported entity properties. See the
[developer notes](docs/client-capabilities.md) for the contracts and checks.

To exercise the AutoLISP library alone, load the saved `request.lsp` with
`C:AICADRUN` inside AutoCAD.

### After an interrupted job

If the process dies or times out while AutoCAD is mid-command, nobody knows how
much was drawn. The engine therefore leaves `outputs/_locks/in_flight.json` in
place, does **not** save the drawing, and refuses to start the next job:

```
A previous drawing job was interrupted while AutoCAD was mutating a drawing,
and its completion state is unknown. Nothing will be retried automatically.
```

This is deliberate: repeating a command that may already have run would duplicate
entities. Open the named document in AutoCAD, see what is actually there, then
delete `outputs/_locks/in_flight.json` to continue.

### When AutoCAD stops responding

Look at the AutoCAD window first. A modal dialog blocks all COM, and a licensing
prompt or the unsigned-AutoLISP security prompt is almost always the cause. Then:

```bash
python main.py doctor
```

It reports `SECURELOAD`, whether the AutoLISP folder is trusted, and whether
AutoCAD is reachable.

### Editing the AutoLISP library

The library stays loaded in the AutoCAD session for speed. While editing `.lsp`
files set `AUTOLISP_RELOAD=1`, or changes will not take effect until AutoCAD restarts.

---

## Three different questions, reported separately

Plan validity and CAD verification both answer *"did we draw what the plan
said?"*. Neither answers *"did the plan say what the user asked for?"* — POC 1
originally passed both while silently omitting grid lines on two of four axes.

| Reported outcome | Question | How |
| --- | --- | --- |
| `plan_valid` | is the plan coherent and within standards? | 13 deterministic checks |
| `requirements_passed` | does the plan do what the AI understood was asked? | coverage arithmetic, plus a labelled AI pass |
| `cad_verified` | did AutoCAD create it? | every entity read back and compared |
| `annotation_complete` | is the annotation complete? | annotation/dimension requirements only |
| `standards_compliant` | does it meet the CAD standards? | text-height and layer checks |
| `human_engineering_approval` | is it engineeringly sound? | **never** — always `not_performed` |

A job is only `success` when the first four hold. Anything else is named:
`requirements_incomplete`, `partial_execution`, `not_cad_verified`, `uncertain`, `error`.

## Requirement completeness

The AI breaks the request into atomic requirements and declares which operations
serve each one. Those claims are **checked, not believed**. A requirement carrying
a `coverage` rule gets an arithmetic verdict:

```json
{"id": "R4", "text": "grid lines through the column centres (horizontal)",
 "coverage": {"dataset": "columns", "mode": "distinct_values",
              "field": "y", "entity_kinds": ["draw_line"]}}
```

Python counts the distinct `y` values in the client's data, counts the
`draw_line` primitives the claiming operations actually produce, and compares.
`every_record`, `distinct_values` and `at_least_one` cover the countable cases.

### Capability invariants

Not everything the user asks for is countable. "Preserve all source values
exactly, including leading zeros" is not a quantity and not part of a table's
requested shape -- it is a property of any operation that draws from a dataset.
Such a requirement used to be unsatisfiable by *any* plan: there was no rule to
count, and a rule-less requirement claimed by a table operation was rejected
outright. The planner was asked to fix something no plan could fix, and the
correction loop spent requests on revisions that were rejected in turn.

These requirements are now settled by **capability invariants**
(`domain/validators/invariants.py`), which the engine proves about itself:

| Invariant | What is proven |
| --- | --- |
| `source_value_preservation` | every drawn value is the source cell: text character for character, numbers by value |
| `record_coverage` | every source record reached the drawing |
| `no_duplicate_records` | no source record was drawn twice |
| `no_fabricated_values` | every data-driven value traces to a source cell |
| `text_fits_cell` | no data-driven text overflows its space |

Verification follows the provenance chain rather than the AI's metadata:

```
operation type -> dataset -> source record -> source field
              -> expanded primitive -> expected value -> actual value
```

The normaliser keeps each record's untouched source cells in
`NormalizedDataset.raw_records`, so "exactly" is checked against the file, not
against the normalised copy of it. A verdict carries that chain as evidence:

```json
{"invariant": "source_value_preservation", "status": "satisfied", "checked": 64,
 "findings": [{"operation_id": "op1", "operation_type": "draw_table_from_data",
               "dataset": "bars_schedule", "sheet": "bars",
               "samples": [{"source_row": 2, "field": "bar_mark",
                            "expected_source_value": "04", "drawn": "04",
                            "method": "exact text comparison"}]}]}
```

No operation has to list such a requirement in `satisfies`: Python derives the
association from the operation types in the plan. The planner may name the
invariant in `requirements[].invariant`, and the engine also recognises the
usual phrasings, so a requirement the planner forgot to wire up is still
verified. A requirement asserting several invariants must satisfy every one.

Nothing here is a free pass. With no data-driven operation in the plan, or no
source provenance recorded, or a declared unit conversion applied, the
invariant is reported **missing** -- as are a lost leading zero, a dropped
record and a text overflow.

A requirement that matches neither a typed rule nor an invariant is reported
**`unverifiable`**, never silently satisfied. A separate small AI call reviews
only those, labelled `ai_assisted`; it is given the facts the deterministic
passes established and can never overturn arithmetic. When a plan is valid but
incomplete the planner is asked to complete it, up to
`MAX_REQUIREMENT_CORRECTIONS` times, and a revision that drops operations is
rejected.

### Presentation the model cannot measure

A column width and a row height are arithmetic over a text-width estimate, so
Python owns them. Leave `width` or `row_height` null and the engine sizes the
column to fit its heading and every value it must display, and the row to fit
the text; a value the user *did* ask for is used exactly as given, overflow
reported and all. A planner guessing 20 mm for a heading needing 35 mm produced
a plan no revision could rescue, because the model cannot measure text.

## Approval security

Execution requires a trusted approval record written by the application's own
approval path, recording the job id, the exact plan hash, the validation result
the approver saw, a timestamp and the source.

`execute_drawing_plan` **has no `approve` argument**: a caller asserting its own
authorisation is not an authorisation. Execution is refused when the record is
missing, rejects, names an untrusted source, carries a different plan hash,
records a failed validation, or is older than `APPROVAL_MAX_AGE_S`. The AI planner
cannot approve its own plan — it is only offered `PLANNING_SAFE_TOOLS`, none of
which can write an approval or touch a drawing. Constraints are re-validated
immediately before the mutation.

## Execution safety

- A **cross-process file lock** serialises CAD mutation; the CLI and MCP server
  are separate processes, so a thread lock would protect neither from the other.
  Stale locks held by dead processes are reclaimed.
- An **in-flight marker** turns an interrupted mutation into a detectable state
  rather than a silent retry (see [After an interrupted job](#after-an-interrupted-job)).
- The working document is confirmed to be the active document before anything is sent.
- Output files are never overwritten — a numeric suffix is added.
- Client input files are opened read-only; an existing DWG is never opened.
- Driver files are deleted when a job finishes.

## AutoLISP security

- **No AI-generated code is ever executed.** The model emits data; only the fixed
  primitive registry produces AutoLISP calls, and the dispatcher is a closed
  `cond` over known operation names.
- **Strings are escaped, not trusted.** The request format is one s-expression per
  line, so a newline in a spreadsheet cell would otherwise split one operation
  into two and the remainder would be read as another operation. Newlines, tabs,
  quotes and backslashes are escaped; other control characters are removed.
  Non-finite and out-of-range numbers are refused outright.
- **Driver files cannot escape** `autolisp/_run/`: the resolved path and extension
  are checked before writing.
- **No AutoCAD security setting is changed** without `python main.py trust-path`
  showing the current state and asking.

**Filesystem permissions.** `autolisp/` is the only directory AutoCAD is asked to
trust, and everything in it is executable by AutoCAD. In production it should be
writable only by the account that deploys the application — never by the operators
who submit drawings, and never by a network share others can write to. Granting
write access to `autolisp/` is equivalent to granting code execution inside
AutoCAD. `outputs/` and `logs/` need write access for the service account only.
This is documentation, not enforcement; see backlog item 5.

## Verification

AutoLISP reads each created entity back out of the drawing database and echoes its
real handle, type, layer and geometry. Python compares all of it against the
primitive that asked for it, at `GEOMETRY_TOLERANCE_MM` (default 0.001): line
endpoints, every polyline vertex, circle centres and radii, arc angles, text
content/position/height, and dimension extension-line origins. Layer counts are
reconciled too. Anything that disagrees makes the job `partial`, not `success`.

This caught four real defects during development: a layer that silently failed to
create because its linetype was not loaded; text sized for a building on a 240 mm
part; dimensions verifying against a DXF field that is only populated on regen;
and a request-file injection via an unescaped newline.

What verification does **not** establish is that the plan was correct. It is a
comparison against the approved plan, not against the user's intent or against
engineering reality.

---

## Input files

`.xlsx`, `.xlsm`, `.csv`, `.json`. PDF, images and existing DWG are recognised and
rejected with a clear "planned, not implemented" message rather than appearing
unsupported.

No schema is assumed. The reader reports sheets, the likely header row, metadata
above it, merged ranges and a profile of every column; the AI decides what the
columns mean. Source rows that cannot be read are reported with a reason and
never guessed at; duplicate identifiers are detected; unit conversions are
deterministic and recorded.

### Sample inputs

Deliberately dissimilar, all synthetic — see [inputs/README.md](inputs/README.md).

| File | Shape | Exercises |
| --- | --- | --- |
| `poc1_column_schedule.xlsx` | Excel, conventional headers, metadata above the header row | data-driven rectangles and tags, grid derived from coordinates |
| `poc2_mechanical_plate.json` | JSON, plate dimensions plus a list of holes | explicit geometry from stated requirements, plus data-driven circles |
| `poc3_equipment_layout.xlsx` | Excel, unfamiliar headers, positions in **metres** | column mapping with a unit scale |
| `sample_columns.xlsx`, `irregular_columns.xlsx` | earlier samples | regular and irregular layouts |

### Verified demonstration outputs

Job directories are generated output and are **not committed** (`outputs/` is
git-ignored), but the verified results are kept on disk for inspection:

| Job | Drawing | Entities | Outcome |
| --- | --- | --- | --- |
| `JOB-20261202-102956-3f0d` | Ground floor column layout | 113 | success — all outcomes verified |
| `JOB-20261202-102313-4638` | Mounting plate | 19 | success — all outcomes verified |
| `JOB-20261202-102525-5ab0` | Plant room equipment setting-out | 23 | success — all outcomes verified |

Inspect any of them with `python main.py show <JOB-ID>`.

---

## Configuration

Copy `.env.example` to `.env`. Every variable the application reads is listed
there with a comment; the template contains **no secrets**.

The project `.env` **outranks** the shell environment: a stale `OPENAI_API_KEY` in
a terminal is otherwise impossible to diagnose from a 401. `OPENAI` is accepted as
an alias, and `OPENAI_BASE_URL` points at any OpenAI-compatible endpoint.

`config/drawing_standards.json` holds units, text-height limits and guidance, and
suggested layers. It is a **placeholder** — replace it with the client's real
standards.

---

## Measured on this machine (AutoCAD 2024, gpt-4.1-mini)

| | POC 1 columns | POC 2 plate | POC 3 equipment |
| --- | --- | --- | --- |
| requirements | 5 satisfied | 5 satisfied | 5 satisfied |
| entities drawn | 113 | 19 | 23 |
| AI tool calls | 17 | 16 | 11 |
| input tokens (cached) | 102,077 (90%) | 81,451 | 52,923 |
| AI cost | $0.0222 | $0.0129 | $0.0089 |
| planning | 97.8 s (3 rounds) | — | 28.8 s |
| CAD execution, warm | ~4.5 s | ~2.9 s | ~3.5 s |

Stage timings are recorded per job in `execution_report.json` under
`job_timings_ms`: file inspection, AI planning, MCP tool execution, plan
validation, requirement verification, approval wait, AutoCAD connection, AutoLISP
execution, drawing verification, DWG saving and total. CAD-only time is never
presented as total drawing generation time.

**These numbers do not demonstrate 600 drawings a week.** They are three small
synthetic drawings on one machine.

---

## Known limitations and production risks

### Not proven

- **Capacity is unvalidated.** Three synthetic drawings on one machine say nothing
  about 600 drawings a week. Real capacity depends on the client's actual
  drawings, concurrency, AutoCAD licensing and runtime behaviour.
- **No regression suite.** Excluded by agreement. Automated regression checks
  against reference DWGs are mandatory before production: Clean Architecture will
  not stop a change to a shared AutoLISP function from breaking another drawing type.
- **No real client data.** Every input here is synthetic and written by us. The
  file-interpretation layer has never met a real client workbook.

### Behavioural

- **Planning is non-deterministic.** The same prompt needed 0, 2 or 3 correction
  rounds across runs, with cost varying roughly threefold. Budget on the worst case.
- **Coverage rules are the AI's own.** Deterministic checking is only as good as
  the rules the model writes. A requirement given no rule falls back to AI review,
  which is labelled but is not proof.
- **Over-counting can still mask a shortfall** when several operation types share
  one requirement without `entity_kinds`. It is flagged, not prevented.
- **No dimension is guaranteed accurate.** Verification proves the drawing
  matches the approved plan. It cannot prove the plan was right. What is
  checked: the geometry AutoCAD created matches the plan to 0.001 mm; values
  taken from a file are copied by Python rather than generated; requirement
  coverage is counted arithmetically. What is **not** checked: that the AI
  mapped the right source column to the right field, that a value the user
  stated in the prompt was itself correct, or that geometry the AI composed from
  a verbal description is dimensionally what the user meant. Designer approval
  and engineering review remain the controls for all three.
- **Presentation judgement is imperfect.** Layout quality — text placement,
  annotation density, what "reads well" — is not guaranteed, and is a further
  reason the approval step exists.
- **The AI occasionally loops** trying to compute geometry per item instead of
  using a `*_from_data` operation. The orchestrator detects the repetition,
  corrects it, and aborts with a specific message if it persists.

### Operational

- **Where the scalability ceiling sits has not been established.** Within CAD
  execution on these three small drawings, `Documents.Add` and session overhead
  dominated rather than AutoLISP (113 entities in under half a second) — but
  that is an observation from single-threaded runs of trivial drawings, not a
  proven bottleneck. Measured end to end, AI planning took 29—98 s per drawing
  against 2—5 s of CAD work, so on the evidence available planning is the larger
  cost, not COM. Neither has been tested under concurrency, with large drawings,
  or against licensing limits. The CAD adapter is replaceable so a .NET or batch
  runtime can be introduced if measurement later justifies it.
- **Cold AutoCAD starts are fragile.** One run lost 126 s to a freshly created
  document whose `.Name` would not resolve. Mitigated with a fallback, not eliminated.
- **A modal AutoCAD dialog blocks everything.** Licensing prompts and the
  unsigned-AutoLISP prompt stop all COM. Mitigated by `trust-path` and a
  fail-fast check, but a licensing prompt is outside the application's control.
- **One AutoCAD, one job.** Concurrency is serialised by a file lock, not scaled.
- **An interrupted job blocks the next one** until a human inspects the drawing
  and clears the marker. Deliberate, but it needs an operator.
- **`autolisp/` is an execution surface.** Write access there is equivalent to
  code execution inside AutoCAD. Permissions are documented, not enforced by the
  application.
- **Token cost scales with planning difficulty, not drawing size.** A 200-column
  layout is one operation; an ambiguous prompt is many rounds.

### Scope

`insert_block` and `set_entity_properties` are declared but not implemented.
There is no web interface, database, queue, batch runner, RAG or multi-agent
machinery, and none is needed for what this does today.

---

## Mandatory production backlog

**None of these are implemented.** They are agreed prerequisites for production
use, recorded here so the gap between the POC baseline and a deployable system
is explicit. The POC is frozen; this is the work that follows.

Each item states what exists today, so the remaining work is unambiguous.

### 1. Bind approval to everything execution depends on

*Today:* the approval record is a plain JSON file in the job directory, bound to
the plan hash and the validation result.

*Required:* a **secured** approval record, bound to the full execution context —
the drawing plan, the normalised datasets, the expanded execution program and
the drawing-standards version in force. Any of these can change after approval
without invalidating it today: editing `datasets/*.json` changes the geometry a
`*_from_data` operation produces while the plan hash stays identical. Approval
must also be tamper-evident; a file an operator can edit is not an authorisation
record.

### 2. Hash source files

*Today:* `input_snapshot.json` records each input file's path, size and
modification time.

*Required:* a cryptographic hash of every source file, recorded at inspection
and re-checked before execution. Size and mtime do not detect an edited
spreadsheet, so a plan can currently be replayed against different data than it
was approved for.

### 3. Restrict unattended approval

*Today:* `--yes` records a `cli_flag` approval and draws without a human looking
at the plan. It exists for development and for the demonstrations in this README.

*Required:* `--yes` must be unavailable, or restricted to an explicitly
configured non-interactive role, in any environment that produces issued
drawings. Unattended operation needs a deliberate, auditable grant — not a
convenience flag available to everyone.

### 4. Verify source provenance for engineering dimensions

*Today:* every primitive carries a `derivation` block naming the dataset, sheet,
row, fields and method behind its numbers. It is recorded and reported.

*Required:* verification that the mapping was the *right* one. The AI chooses
which column means what; a plausible but wrong mapping turns correct data into a
wrong drawing, and nothing currently detects that. Dimensions that carry
engineering consequence need their provenance checked against the client's own
schema or confirmed by the designer, not merely logged.

### 5. Enforce filesystem permissions on executable AutoLISP directories

*Today:* the permission model is **documented** in this README. Nothing enforces it.

*Required:* `autolisp/` must be verifiably writable only by the deployment
account, checked at startup and refused if not. Write access to that directory
is equivalent to arbitrary code execution inside AutoCAD, so a deployment that
leaves it writable by operators or on a shared network path is not safe to run,
however carefully the documentation is worded.

### 6. Verify stable AutoCAD document identity

*Today:* the working document's name is compared against the active document
immediately before the command is sent.

*Required:* identity that survives the whole operation and cannot be confused by
a name. Document names are reused across a session (`Drawing5.dwg` reappears
after a Save As), nothing prevents a user switching documents mid-job, and the
name check is a point-in-time snapshot. A stable handle, re-asserted around the
mutation, is needed before unattended operation.

### 7. Report drawing-standard deviations instead of substituting

*Today:* an unavailable linetype is silently replaced with `Continuous` and the
layer is created anyway. A note goes to the AutoCAD console and nowhere else.

*Required:* every deviation from the requested drawing standards — unsupported
linetype, substituted colour, unavailable text style, a layer name the client's
standard does not permit — must be recorded in the execution report, surfaced
before approval, and counted against standards compliance. Silent substitution
produces a drawing that looks finished and quietly does not meet the standard.

### 8. Automated regression verification

*Today:* none, by agreement. All verification is manual.

*Required:* an automated regression suite comparing generated output against
approved reference DWGs, covering every supported drawing type, run before every
release. Clean Architecture does not prevent a change to a shared AutoLISP
function from breaking an unrelated drawing type — only a regression check does.
This is the single largest gap between the POC and a maintainable system.

### 9. Validate the real operating envelope

*Today:* three small synthetic drawings, single-threaded, on one workstation.

*Required:* measurement against real client workloads of end-to-end latency
(including AI planning, which dominated here), concurrency behaviour under
several simultaneous jobs, AutoCAD licensing limits for unattended and parallel
use, and recovery from interruption, COM loss and AutoCAD restarts. Until this
exists, no throughput claim — including the 600-drawings-per-week target — can
be substantiated.

---

## Next milestone

Real client input files, real prompts, real CAD standards and reference DWG
drawings. Those will determine how much of the drawing catalogue the generic
operation set already covers, what has to be added, and whether the throughput
target is reachable on desktop automation.

For the client sample inventory, offline preflight, budget controls, and
read-only DWG acceptance process, see [Sample acceptance](docs/sample-acceptance.md).
