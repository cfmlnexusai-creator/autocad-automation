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
  Section 14 covers the stated-value check and the coincident-geometry check.
  404 checks pass (section 15 covers the native entity edits, section 16 the hatch voids).
- [x] Nested engineering JSON is usable as written: a named nested object
  becomes a one-record sheet whatever it contains, a short numeric array
  becomes one column per ordinate, and a list of plain values becomes indexed
  rows. Before this, a bearing-plate file reached the model as a thirty-row
  key/value list and planning gave up after 22 tool calls.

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

### Stage I (brought forward) - a requirement's stated values are verified

Section 25 demanded this and nothing did it, so it was done out of Section 29
order. Every other stage compares the drawing with the approved plan, or counts
the entities a requirement produced; none read the numbers in the requirement
itself. `domain/validators/stated_values.py` extracts the quantities a mandatory
requirement states and requires each to appear in the geometry of the operations
claiming it -- directly or as a diameter from a radius, a side length or overall
size from a polyline, a centre, an included angle, an arc sweep from a bulge, a
pitch circle from a polar array, or a count of entities drawn.

Measured before it was allowed to gate anything: no findings on eleven
previously accepted jobs or the 16-requirement capability fixture, and exactly
the real fault on the faulty job. It now fails the requirement report, drives a
correction round, and cannot be resolved by the semantic pass, because it is
arithmetic rather than judgement.

Known limits, stated rather than papered over:

- A stated size that happens to equal an incidental side length is credited, so
  a wrong shape of the right overall size can still pass.
- A fault with no number in it is invisible to this check. The hatch-island
  fault below is the live example.

#### What it caught, and what it cost to find

`JOB-20261203-155358-f38e` reported success on every stage while being wrong
against its own source in five ways. The same prompt and file now produce
`JOB-20261203-165321-764e`, verified independently against the source file:

| Source states | Then | Now |
| --- | --- | --- |
| 8 bolt holes on a 220 PCD, first at 22.5 deg | 1 hole | 8 holes, radii 110.000, bearings 22.5 to 337.5 |
| hexagonal boss 90 across flats | irregular, 150 by 60 | regular, 90.0000 across flats |
| slot ends semicircular | bulge 0.5, a 106 deg sweep | bulge 1.0, true semicircles |
| dimension one bolt hole diameter 26 | radius dimension on the plate centre | diameter dimension on a real hole |
| three general notes | one | three |
| hatch the sectioned steel | fill over the whole plate | still a fill over the whole plate, no islands |

Six defects in the engine were found by running it, not by reading it:

- A polar array with `rotate_items` false drew every copy at the first position.
- `AddDimDiametric` takes two opposite chord points, so a diameter dimension
  measured 90 on a 90 radius.
- A stated first-bolt angle could not be satisfied by correct work, because the
  array recorded only its sweep offsets and not its bearings.
- The correction feedback offered to restate the requirement, which the
  correction path forbids, so the planner resubmitted a rejected plan.
- The workflow's correction loop only triggered on coverage gaps, so the new
  finding never got a round.
- An explicit circle drawn on top of an array hole left nine circles where the
  source states eight, and every stage passed. Identical geometry of one kind on
  one layer is now a contradiction.

#### Planner cost and reliability, measured

- A complex source file has a sheet per component. A sheet inspection now
  reports `values_complete` when its column samples are the whole sheet, so a
  one-record component sheet needs no further call.
- `MAX_TOOL_CALLS` raised from 24 to 40. Three live runs in a row reached the
  submission with one call left and got the bolt circle wrong each time; the run
  that succeeded used 39.
- `calculate_point_on_circle` and `calculate_polar_positions` added. Nothing
  returned a point on a stated pitch circle, so the planner kept reaching for a
  per-record operation over a one-record dataset.
- First-attempt success is not yet reliable on this sample. Of five live runs of
  the same prompt and file: one succeeded with one correction round, one was
  blocked by the stated-value gate, one by budget exhaustion, one by a planner
  loop on `calculate_offset`, and one asked for clarification it did not need.
  This is the next thing to measure properly.

### Still open in Stage B

- [x] Hatch islands. `domain/validators/hatch_voids.py` compares each hatch
  boundary with the geometry drawn around it and reports any closed shape
  wholly inside it that is not a declared island. Only closed shapes count: a
  line, a dimension or a label over a hatched region claims nothing about
  material. The finding fails the requirement report, drives a correction, and
  the semantic pass cannot wave it away.

  Run over the jobs already on disk it found the fault in every one of the nine
  bearing-plate drawings, including the accepted
  `JOB-20261203-165321-764e`, whose hatch covers the boss, the slot and all
  eight bolt holes. Four other jobs with hatches produced no finding.

  Three live runs then showed the correct drawing was not expressible. The
  eight bolt holes come from `array_pattern`, so the engine places them and the
  planner has never seen their coordinates; it cannot list them as islands
  however the feedback is worded. `add_hatch` now takes `island_operations`,
  the ids of the operations whose outlines are the voids, resolved during
  expansion in the same way a `*_from_data` operation resolves a dataset.

  Verified natively with `python tools/verify_hatch_islands.py`: seven islands
  resolved from two named operations, AutoCAD reported eight loops, and the
  area it measured equalled the predicted 88677.933 exactly. A circular void is
  taken round at 32 segments in both the expander and the check, so a hole is
  recognised as its own island; that approximation leaves the filled area about
  20 units above the true value for six 13-radius holes, which is recorded here
  rather than hidden.

  Two defects came out of that verification. The signature used to decide
  whether a correction is repeating itself ignored hatch voids, so a round that
  declared two of three islands looked like no change and a strictly better
  plan was thrown away. The progress ranking counted hatches-with-findings
  rather than voids, so fixing ten of eleven holes scored as no progress. Both
  are fixed and covered. Separately, the expander subtracted island areas
  without checking the islands were inside the boundary, so an island hanging
  outside produced a wrong predicted area and a failure with a number instead
  of a reason; that is now refused at expansion with the operation named.
- [x] Modification operations on an existing drawing. `move`, `copy`,
  `rotate`, `scale`, `delete` and `set_layer` apply by handle through
  AutoCAD's own methods, alongside the existing circle-radius and text edits.
  Each one is predicted in Python first (`domain/entity_edits.py`) and the
  saved drawing is compared against that prediction, so nothing is accepted
  because AutoCAD reported no error. Edits of different kinds compose on one
  entity; repeating a kind, or editing something this revision deletes, is
  refused. Naming a layer the drawing has not got creates it, and the
  prediction says so.

  Verified live. `outputs/projects/move-test/rev-000001`, from the ordinary
  instruction "Move the bolt hole at the top right 15 units to the left, and
  put it on layer DRILL." Re-inspecting both revisions independently
  afterwards: 20 entities before and after, handles identical, exactly one
  entity changed (X 311.626749 to 296.626749, a displacement of -15.000000,
  layer BOLT_HOLES to DRILL), the other 19 byte-identical, DRILL added to the
  layer table and no existing layer disturbed. One API call, 2,544 input
  tokens of which 2,304 cached, 54 output.

  Three defects came out of that live run and none of them from the offline
  suite: the revision tool sent a `oneOf` schema OpenAI's strict mode rejects;
  the one-edit-per-handle rule refused "move it and change its layer", which is
  a single ordinary instruction; and assigning an entity to a layer that does
  not exist fails in AutoCAD with "Key not found".

  Mirror, offset, trim, extend, break, join and stretch are deliberately absent
  rather than approximated: their results come from AutoCAD's own curve
  intersection and selection behaviour, so a Python prediction of them would be
  a second geometry engine, and a mismatch would prove nothing about the
  drawing. `describe_support()` reports each one with its reason, and the
  planner is only ever shown what can be verified.
- [ ] Paper-space layouts and viewports. Probed and reachable (`AddPViewport`
  with `CustomScale`); not yet exposed as operations. Sheets are composed in
  model space.

### Correction behaviour, measured

Five live bearing-plate runs while the hatch work was in progress:

| Run | Undeclared voids | Outcome |
| --- | --- | --- |
| 1 | 3 -> 1 | correction budget exhausted, refused to draw |
| 2 | 3 -> 1 -> 3 | regression rejected, best plan kept, refused to draw |
| 3 | 11 -> 1 -> 2 | regression rejected, best plan kept, refused to draw |
| 4 | 9 -> 9 | repeat rejected on the first round, stopped paying |
| 5 | n/a | planner looped on `calculate_rectangle_vertices` and never submitted |

Every one refused to publish a drawing that claims material over a void, which
is the behaviour wanted. None of them converged to zero, which is why
`island_operations` exists: runs 1 to 4 were being asked for something they
could not express. Run 5 is the already-recorded planner reliability variance
on this sample, not a hatch problem.

Correction rounds beyond `max_requirement_corrections` are now granted only
while each round strictly improves the report, up to `max_correction_ceiling`.
Surrendering mid-convergence wasted the rounds already paid for.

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
  for additional categories. The stated-value check closes part of this for any
  value a requirement names; a source value the requirement never mentions is
  still unchecked.
- [ ] Keep unresolved client shape codes and missing engineering decisions
  explicit.

Viewport fallback evidence: the built-in MVIEW command created a fresh AcDbViewport on SHEET-A1. Native readback of outputs/viewport-mview-1796365017605170800.dwg matched its new handle, center (210,148), size 300 by 200, enabled display and scale 0.5. Two pre-existing viewports were excluded by handle. Planner integration remains open.

## Master-plan completion check, 4 December 2026

Section 32 remains open. The regression suite passed 404 checks. All eight stored DWGs across drill-revisions, move-test and reinforcement-review matched their revision checksums. All five edited revisions matched the parent chain and had passing saved verification reports. These checks used stored evidence; this audit did not rerun generation or native readback.

| Section 30 project | Evidence available | Outstanding acceptance |
| --- | --- | --- |
| A, structural | Reinforcement detail and two heading changes | Revised engineering input with dependent geometry, section and schedule updates |
| B, mechanical | Drill drawing, sequential bore edits and bearing-plate work | One complex project demonstrating all required features and dependent revisions |
| C, architectural | Word opening register and verified elevations | Coordinated floor plan, related views and multiple verified changes |
| D, existing DWG | Isolated revisions, changed and preserved geometry, and passing native comparison records | Coverage is demonstrated for the tested edits |
| E, persistence and recovery | Parent chains, persistent history and continuation across terminal runs | Controlled fault and verified recovery or rollback on a complex resumed project |

Stage B remains active. Native viewport creation and readback are demonstrated. Paper-space sheet creation through the normal planning and execution path still requires implementation and acceptance. Continue tracking later stages separately.

## Mandatory client structural benchmarks

All four supplied PNGs are required at 1:50. Each case remains open until a generated DWG, visually reviewed sheet, independent native comparison and verified follow-up revision exist.

| Reference | Local input under sample-inputs/inputs | Acceptance details visible in the reference |
|---|---|---|
| sample1.png, SECTION-PC2 | pc2_section.json | 4330 width, 2000 vertical dimension, C1 at 400, foundation SSL -1.600, bent reinforcement, pile breaks, local cover and revision 01 |
| sample2.png, PILE CAP-PC2 (3NO'S) | pc2_plan.json | Four piles, C1, 4330 and 4180 dimension strings, additional bars, side-face and shear callouts, section arrows and dimensioned shapes |
| sample3.png, SECTION-PC5 | pc5_section.json | 2090 width, SW1 at 300, 2000 vertical dimension alongside 1915, local cover and shear hook callouts |
| sample4.png, PILE CAP-PC5 (2NO'S) | pc5_plan.json | 2090 by 5830, two piles, edge wall, side-face mark 15 and hook mark 23, clouds, triangles and linked section indicators |

The member schedules span multiple views. Establish verified placement, section assignments, bend definitions and precedence of local revisions before exact generation. Both sections show revised side/bottom cover callouts of 75/110 while the PC5 plan JSON cites general side/bottom values of 50/150. Keep these as separate source claims. Raster pixel distances and extracted PDF paths do not establish model coordinates.

Live sheet revision drill-revisions/rev-000003: OpenAI and MCP planned a captioned DRILL-REVIEW layout, native AutoCAD created it, and saved readback checked viewport dimensions, center, target, scale, caption and preservation of prior content. First attempt hit a busy COM setter; second requested caption clarification; third passed after fixes. Multi-view composition, title blocks and plotted visual acceptance remain open.

## Four demonstration views generated through start.bat

- PC2-plan — JOB-20261204-063553-eaea, 57 native entities independently verified against its synthetic input.
- PC2-section — JOB-20261204-063617-b37f, 41 native entities independently verified against its synthetic input.
- PC5-plan — JOB-20261204-063640-ceea, 55 native entities independently verified against its synthetic input.
- PC5-section — JOB-20261204-063704-2931, 40 native entities independently verified against its synthetic input.

Exact client acceptance remains open for all four. Deliverables and prompts: outputs/client-level-demonstrations-063553. The first runs exposed a dataset-format check that excluded single views and inconsistent submission coverage metadata. Corrections were made before the passing batch. Next: asymmetric face cover, slab shoulders and pile break profiles, then add revision symbols and compare plotted 1:50 sheets. Reconfirm local mark and hook geometry from the issued detailing revision.

Apply [the mandatory review procedure](../REVIEW.md) to every drawing and revision. The four client-level schematic outputs failed reference acceptance.

Reviewed section updates: PC2 JOB-20261204-065025-c9d9 and PC5 JOB-20261204-065054-e7d4. Reopened demonstration DWGs match the new connected cap/slab boundaries, curved pile breaks, support labels and extra native dimensions; both still fail the independent client inventory. Evidence: outputs/section-shoulder-review. Slab projections of 850 mm each are synthetic. Next unresolved items include per-face cover with actual reinforcement clearance, local dimension chains, bar-section symbols, revision clouds and 1:50 sheet presentation.
