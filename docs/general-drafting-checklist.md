# General drafting implementation and acceptance checklist

The master specification is [plan.md](../../plan.md). Follow the Stage A through
Stage J execution order in Section 29 and the acceptance criteria in
Sections 30-32. This checklist records evidence and open work under that
specification. Use live terminal jobs and independently reopened files as
acceptance evidence, and keep plan agreement separate from source agreement.

Baseline commit for this work: `c7a5154`.

## Stage A - baseline (done)

- [x] Repository audited against Sections 5-6. 246 regression checks and the
  environment check (live AutoCAD 2024, configured OpenAI model) passed before
  any change. Recoverable baseline committed.

## Stage B - reusable CAD foundation (in progress)

- [x] Capability probes against live AutoCAD established what the installed
  release supports. `entmake` cannot build radial or diametric dimensions;
  those use the ActiveX model-space methods. Hatches are created
  non-associative from a temporary boundary that is then deleted, so one
  operation leaves exactly one entity.
- [x] Added operations: `draw_ellipse`, `draw_polygon`, `add_mtext`,
  `add_hatch` (patterns, solid fill and islands), `add_radial_dimension`
  (radius and diameter), `add_angular_dimension`, `add_ordinate_dimension`,
  `define_block`, `insert_block`, `insert_blocks_from_data`, `array_pattern`
  (rectangular, polar and path distributions over a polyline, circle, text or
  block shape).
- [x] Verification extended for each: a hatch is checked on the filled area
  Python computed from the boundary less its islands, a dimension on the value
  AutoCAD measured, an insertion on its block, placement and every attribute
  value.
- [x] `python tools/verify_capabilities.py` draws all 26 non-sample operation
  types in one live job, then reopens the saved DWG. Job
  `CAPS-20261203-153752-32bf`: 93 primitives, 87 entities, readback passed,
  reopened comparison passed, native types include ELLIPSE, 2 HATCH, MTEXT,
  radial/diametric/3-point-angular/ordinate dimensions, 7 block references and
  the `CAP_TAG` definition.
- [x] A live run caught a real defect the offline suite could not: a diameter
  dimension measured 90 on a 90 radius, because `AddDimDiametric` takes two
  opposite chord points rather than a centre and a chord. Both chord points are
  now computed in Python and the regression suite asserts the measured value.
- [x] Offline regression section 13 covers the new capabilities, their failure
  modes and the registry gates (every entity-creating primitive declares a DXF
  type, is dispatched by the runner, and every library file is loaded).
  314 checks pass.
- [x] Nested engineering JSON is usable as written: a named nested object
  becomes a one-record sheet whatever it contains, a short numeric array
  becomes one column per ordinate, and a list of plain values becomes indexed
  rows. Before this, a bearing-plate file reached the model as a thirty-row
  key/value list and planning gave up after 22 tool calls.
- [ ] Modification operations on an existing drawing: move, rotate, scale,
  mirror, copy, offset, erase and per-entity property edits, with pre/post
  comparison of unrelated handles. The current revision editor supports only
  circle radius and single-line text changes.
- [ ] Paper-space layouts and viewports. Probed and reachable
  (`AddPViewport` with `CustomScale`), not yet exposed as operations. Sheets are
  currently composed in model space.

### Live-run findings (Stage B)

Two defects passed every offline check and only appeared in live jobs.

- A polar array with `rotate_items` false drew every copy at the first
  position: one angle distributed the copies and turned them. Eight bolt holes
  became eight coincident circles, and every verification stage passed, because
  each circle matched its own primitive and nothing compared the primitives
  with each other. Placement and item orientation are now separate, and an
  array that would put two copies at one position is rejected at expansion.
- `AddDimDiametric` takes two opposite chord points, so a diameter dimension
  measured 90 on a 90 radius. Both chord points are now computed in Python.

### Open: source-level verification of explicit geometry

The dominant remaining risk, and the reason `plan.md` Section 25 insists on it.
Job `JOB-20261203-155358-f38e` (bearing plate, live, ordinary prompt) reported
success on every stage the engine has -- plan validation, 9 of 9 requirements,
readback of 11 entities, reopened comparison -- while the drawing is wrong
against its own source file:

| Source states | Drawing holds |
| --- | --- |
| 8 bolt holes on a 220 pitch circle | 1 hole |
| hexagonal boss, 90 across flats | an irregular 6-gon, 150 by 60 |
| slot ends semicircular | bulge 0.5, a 106 degree sweep |
| hatch the sectioned steel | SOLID fill over the whole plate, no islands |
| dimension one bolt hole diameter | diameter dimension on the plate centre |

Nothing is defective in the verification that exists: it proves the drawing
matches the approved plan, and that each requirement has a counting rule that
passes. What no stage checks is whether the plan's own numbers agree with the
values the source file states, for geometry the model wrote explicitly rather
than through a `*_from_data` operation.
`compare_saved_values_to_source` closes that loop only for text drawn from a
dataset. The next piece of work is to extend it to explicit geometry using the
`OperationSource` each operation already carries, and to require a source
reference on any operation whose numbers came from an input file.

## Stage C - MCP integration

- [x] New capabilities are discoverable: `get_supported_operations` summarises
  them, and `how_to_choose` now routes repeated geometry, region fills, symbols
  with attributes, circular and angular dimensions, multi-line notes, ellipses
  and polygons. `insert_block` is no longer reported as unimplemented;
  splines, trim/extend and paper-space layouts are reported as unsupported.
- [ ] Capability search and read-only/mutating separation reviewed against
  Section 15 for the modification tools.

## Stage D-E - prompts, context and project state

- [ ] Section 7 prompt layering and a context assembler that retrieves by task.
- [ ] Section 10 persistent project state: conversation history, approved
  requirements, component mappings and dependencies.

## Stage F-G - adaptive generation and conversational modification

- [x] Runtime skills select from ordinary phrasing. The matcher folds English
  plurals and accepts a different word order, so "add grid bubbles with member
  marks" reaches `symbols-and-attributes`. Selection is capped at three.
- [x] Catalogue extended to 18 skills, including `repeated-components`,
  `region-hatching`, `symbols-and-attributes`, `architectural-plans` and a
  `general-drafting` fallback that a specific skill always outranks.
- [ ] Section 21 follow-up workflow on the existing drawing state.
- [ ] Section 22 revised source file comparison.

## Earlier verified evidence (retained)

- [x] Natural prompt for a two-view reinforcement detail, with source
  comparison and preview. Job `JOB-20261203-142226-bde1`.
- [x] Native opening elevations from a Word table and its accompanying
  paragraph. Job `JOB-20261203-142335-3eed`. Three closed profiles
  independently matched the supplied corners, sizes, layer and units.
- [x] Verified CSV/PDF mechanical output: job `JOB-20261203-142810-1e37`. Five
  circles matched the source centres and radii, all on DRILL, with no
  additional entities.
- [x] Readers for DOCX, XLS, vector PDF, raster OCR, DXF and read-only DWG
  model/layout/block records. OCR coordinates are page or image coordinates and
  cannot establish engineering dimensions.
- An earlier CSV/PDF bore job (`JOB-20261203-142646-af8a`) agreed with its plan
  while drawing unauthorized grids on the wrong layer. Excluded from accepted
  examples.

## Open work carried forward

- [ ] Exercise mixed-format bore generation repeatedly and gate final acceptance
  on source restrictions independently of AI claims.
- [ ] Verify legacy workbook displayed identifiers and formatting, merged cells
  and formulas, Word headers/footers and embedded references, CAD block
  transforms, and full vector/raster geometry interpretation.
- [ ] Verify workflow selection from unfamiliar structural inputs across files
  without the prepared reinforcement contract.
- [ ] Measure and reduce repeated dataset preparation in architectural
  planning. The first accepted register consumed 23 calls; with the skill and
  note excerpts the same prompt took four (`JOB-20261203-143009-3557`).
- [ ] Coordinate multiple drafting stages, professional layouts, viewports and
  plotted sheets.
- [ ] Implement approved existing-DWG changes on an isolated copy with pre/post
  comparison of unrelated handles and geometry.
- [ ] Implement bounded, authorized correction after saved-DWG inspection and
  test fault recovery. The current path reports the mismatch.
- [ ] Integrate independent source-level acceptance into ordinary terminal jobs
  for additional categories. Plan-to-native agreement alone is insufficient.
  See "Open: source-level verification of explicit geometry" above; this is now
  the highest-priority item, with measured evidence.
- [ ] Keep unresolved client shape codes and missing engineering decisions
  explicit.
