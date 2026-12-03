# Engineering drafting Version 2

The existing CLI, workflow, schema validation, approval, AutoLISP execution and COM adapter remain the execution path. Version 2 begins with two separate flows.

## Reference reproduction

Use read-only native inspection to find view boundaries and compare them with source evidence. Keep the source DWG in private storage. Inspect the candidate native region using WCS bounds. Record crossing entities and unresolved attribution before reviewing an explicit handle list.

    python main.py inspect-region --input source.dwg --bounds XMIN YMIN XMAX YMAX --output region.json
    python main.py reproduce-reference --input source.dwg --selection reviewed-selection.json --output reference-for-review.dwg

The selection stores the original SHA-256 and approved native handle list. The adapter opens the original read-only, validates model-space ownership, writes a native Wblock to a temporary staging directory, then reopens the candidate independently. It compares geometry, layer/display properties, identifiers that carry semantic meaning, and dependent block content. It publishes the new file only after the comparison passes and the original hash is unchanged. AutoCAD can rename anonymous block definitions during cloning, so compare their contents and origin. Model coordinates and declared INSUNITS are preserved. Paper composition, crossing objects and engineering approval are separate acceptance items.

## Approved parameter workflows

Keep reference reproduction separate from engineering generation. Identify the approving engineer and governing source revision before applying structural decisions. Require model datum, scope of each view, approved concrete/pile/column geometry, cover, rebar assignments, bend definitions, and relevant detailing conventions. Report gaps and halt the affected engineering operation. PDF plot geometry and conflicted schedules are review inputs.

Run `python main.py check-pile-cap --input approved-parameters.json` to validate the strict rectangular plan input and preview its registered operations. All run paths, translations, quantities, cover and callouts come from the approved parameters. The preview does not create a DWG or determine an engineering design.

## Runtime skills and MCP

Add a declarative record to config/drafting_skills.json with a stable ID, semantic version, phrase triggers, scoped input prerequisites, registered operations, verification checks and capability status. Keep workflow instructions concise. The planner injects at most two matching procedures and records their SHA-256 and versions in the job request. Runtime skills contain no executable code.

The find_drafting_skills tool discovers procedures. query_reference_region reads bounded pages of an already prepared job-local reference_index.json. The planner is shown the region tool only if that job has a prepared index. The check_pile_cap_parameters tool validates supplied inputs for the pile-cap skill. These tools are planning-safe. CAD mutation and publishing remain terminal and approval controlled.

## Adding an operation

1. Identify the confirmed source field, native entity and saved verification evidence.
2. Extend the Pydantic operation and domain expansion. Keep existing canonical hashes stable for omitted defaults.
3. Add deterministic execution to the existing AutoLISP module. Return the entity handle, completion status and native readback.
4. Check coercion, geometry bounds, topology and existing replay behavior.
5. Preserve an approved input/output example outside Git when it contains client data. Test original-file integrity and independent native readback before claiming verification.
6. Publish the capability through review. Keep unsupported workflows labeled as such until their own fixtures pass.

The initial polyline extension accepts a signed bulge per segment, including the closure segment when closed. Python checks segment cardinality and distinct endpoints. AutoLISP creates a native LWPOLYLINE and reports its actual bulges. Saved native verification compares the segment curvature independently.

## Pilot measurement

Track engineer preparation, planning, CAD execution, independent verification, review and correction time per approved fixture. Record failed cases and manual interventions. Compare total elapsed engineer time with the corresponding manual task before estimating productivity gains. Use transcripts as workflow ideas. Engineering facts and trusted expectations come from approved project sources.
