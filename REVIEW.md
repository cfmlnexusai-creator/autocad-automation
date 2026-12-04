# Mandatory CAD implementation and acceptance review

## Authority and scope

The existing `../plan.md` is the authoritative product specification; `docs/general-drafting-checklist.md` is the persistent implementation tracker. This document adds quality gates, not a replacement architecture. The product remains a general-purpose conversational Windows terminal application: arbitrary supported input structures and multiple files, ordinary prompts, complex native DWG generation, subsequent modifications, revised inputs, persistent context and revisions. Preserve working Python, OpenAI, MCP, AutoLISP and native AutoCAD capabilities. Do not hardcode benchmark identities.

## Ownership and continuation

The coding agent owns implementation, testing, inspection, diagnosis, repair and retesting. Do not delegate routine visual QA to the owner. After each task, record evidence and select the next actionable requirement. Routine authorized API and CAD execution may proceed without repeated approval. Avoid duplicate tests and ineffective retries. If an execution limit or genuine external blocker intervenes, checkpoint the exact failing requirement, evidence, current commit and next action; continue independent work where possible. Never claim completion based on a checkpoint.

## Reference inventory before generation

For each reference, establish an independent requirement inventory before inspecting the candidate. Assign stable IDs, source references, view/component relationships, required representations, numerical tolerances and presentation criteria. Include all relevant geometry, reinforcement paths and cross-section symbols, bends/hooks, bar distributions, shape diagrams and dimensions, full callouts, covers, slab extensions, pile break lines, section markers, revision clouds/triangles, styles, titles, scales and sheet composition. The PC2 and PC5 plan and section images are four separate mandatory structural benchmarks. Do not derive the acceptance inventory solely from the candidate plan or from entities that happen to exist.

Use original DWG, schedules, PDFs and revision information to resolve authoritative parameters. Record conflicts (including cover values and bar assignments) rather than silently selecting values. Maintain separate exact-client and fully specified demonstration cases. Demonstrations must retain the full detailing complexity and be marked not for construction. Missing client data blocks exact acceptance only; it does not excuse missing generic capabilities or schematic substitutes.

## Mandatory development review loop

1. Read the specification, tracker, reference inventory and current code; identify the next failing requirement.
2. Inspect runtime inputs, prompt/context versions, selected skills, MCP calls, plans, geometry code and native routines. Fix the root cause using reusable capabilities.
3. Run targeted deterministic tests, then exercise the actual `start.bat` application workflow with ordinary prompts and live OpenAI/MCP/native AutoCAD execution. No manually corrected plans, historical outputs or copied reference entities masquerading as independent generation.
4. Reopen the saved DWG and independently inspect native geometry, dimensions, entity properties, relationships, source values and view consistency against the requirement inventory.
5. Plot/render the actual saved drawing. Inspect the resulting image directly with a vision-capable reviewer, not just a file-existence check. Compare reference and candidate at matched view extents and scale, with detail crops where necessary. Use native inspection for exact dimensions; do not infer them from pixels.
6. Record each discrepancy by requirement ID, severity, view, observed evidence, expected result, suspected cause and corrective action. Treat missing details, placeholder shapes, unreadable labels, wrong leader attachments, avoidable collisions, wrong dimensions and inconsistent views as failures. Color/background differences alone are not material if plotted conventions match.
7. Repair the underlying capability, input mapping, prompt, skill, layout or verification defect. Regenerate or modify affected components; preserve unrelated content. Rerun failed checks and relevant regression checks. Compare the new output to the reference again.
8. Repeat while actionable defects remain and execution limits permit. Detect repeated identical failures; change the diagnostic approach rather than retrying blindly. A blocked case is not a pass. Continue other actionable requirements.
9. Run a final independent review against the original inventory, not the latest generated plan. Record artifacts and results in the tracker. Do not mark a benchmark accepted while any material discrepancy remains.

## Runtime review and correction

The application must implement a bounded observe-plan-execute-inspect-correct-verify workflow. Assemble stable system/developer instructions and relevant project context, user instructions, skills, tool definitions and feedback. Keep authoritative numerical requirements outside generated summaries. Use validated registered tools and deterministic geometry; do not execute unrestricted generated code.

After generation or modification, inspect native entities and actual rendered output. Check independently established requirements, component completeness, relationships, dimensions, annotations, leader routing and presentation. Return structured findings to the planner for targeted repair. Use checkpoints, timeouts, progress detection and bounded retries. Preserve the last valid revision on failure. Never label an unresolved candidate verified. Runtime limits must not be removed to force a pass; development must address recurring failures at their root.

## Acceptance gates (all applicable gates required)

- **Source:** authoritative inputs and provenance recorded; conflicts resolved for exact-client acceptance, or explicit demonstration assumptions recorded separately.
- **Completeness:** every required component and representation present; no placeholder bars, shape diagrams or omitted details.
- **Native:** saved DWG reopened; independent numerical and relationship checks pass at specified tolerances.
- **Visual:** actual plotted preview reviewed against reference; professional detailing, readable annotations, appropriate scale, no material collisions or missing content. Exact reproduction requires matching material geometry and presentation, not merely similar outlines; pixel identity is not a substitute for native correctness.
- **Workflow:** ordinary terminal prompts, automatic skill/tool discovery, actual live AI and native execution; no manual plan edits or hidden sample-specific logic.
- **Conversation:** meaningful sequential geometry changes and revised source files update dependent geometry, sections, dimensions, annotations and schedules; unrelated entities preserved; revision history verified.
- **Persistence/recovery:** restart and resume; controlled fault recovery or safe rollback on a complex project.
- **Generalization:** unseen sufficiently specified variants using the same reusable capabilities and different input structures; remaining structural, mechanical and architectural acceptance in Sections 30–32 of the master plan.

## Evidence record per candidate and revision

Record case ID, exact-client/demonstration classification, input hashes and provenance, reference paths, actual prompt, commit, prompt/skill/tool versions, DWG and preview paths, native verification report, visual comparison report, requirement-level pass/fail results, defect list, repair history, regression results, API usage, and whether execution was first-attempt, automatically corrected or manually intervened. Record parent revision and preservation checks for modifications. Keep failed evidence for diagnosis. Use statuses NOT IMPLEMENTED, IN PROGRESS, IMPLEMENTED UNVERIFIED, VERIFIED, or BLOCKED with a precise reason.

## Completion rule

Passing regression counts, successful tool calls, checksum audits, standalone schedules, viewports and schematic drawings are not product acceptance. Exact-client benchmarks and demonstration benchmarks are separate. Verified drafting is not professional structural design approval. Report completion only when the applicable gates and master plan acceptance criteria are evidenced; otherwise report exact outstanding defects and continue actionable implementation within execution limits.
