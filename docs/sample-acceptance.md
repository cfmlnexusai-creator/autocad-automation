# Client sample acceptance

The runner discovers the client input and prompt pairs in `sample-inputs/` and the
synthetic fixtures in `inputs/`. It records input readiness, required
capabilities, source references, and job evidence for each case. Source picture
crops can support view identification. Recovering exact coordinates and
view-specific reinforcement requires an engineering mapping to the native
source.

## Offline preflight

```powershell
python tools/run_sample_acceptance.py --list
python tools/run_sample_acceptance.py --all --stage offline
python tools/regression_check.py
```

Use `--reference-file` to record the checksum of a CAD source, workbook or
archive. Use `--reference-export` to attach evidence from a read-only DWG
inspection. The offline stage inventories data and writes reports without
calling OpenAI or starting a CAD generation job.

## Budgeted acceptance

```powershell
python tools/run_sample_acceptance.py --category schedule --stage plan --budget-usd <approved-cap>
python tools/run_sample_acceptance.py --sample pc2_bar_schedule --stage cad --approve-cad --budget-usd <approved-cap>
python tools/run_sample_acceptance.py --resume <acceptance-run-id> --retry-failed --stage cad --approve-cad --budget-usd <approved-cap>
```

The CAD approval flag is an explicit developer authorization for the designated
sample scope. The runner uses the regular planning and execution services,
retains per-job approval hashes, and serializes AutoCAD access. It checks an
estimated spend ceiling before each paid request and limits the number of calls
per sample. One requirement correction may be attempted. Request reservations
are recorded locally for interrupted runs. Reported charges are estimates
based on the configured pricing.

Each run writes new report snapshots below `outputs/acceptance/`. Each attempt
keeps its own job directory. Only a fully checked DWG is copied into the
run's verified drawing directory. For schedules, verification compares source
cells and their order with the expanded table, then independently compares
the reopened saved DWG's geometry, text values, justification, and bounds with
that program. View-specific comparison remains an engineering input dependency
for the partial pile-cap files.

## PC2 live planning investigation

The earlier job's log retained three schema rejection events without the
failed submissions. The latest retained failed trace shows three
`requirements[].table` fields sent as strings. A later revision applied
`draw_table_from_data` as a primitive filter. The table expanded to 93
entities and held all 64 data cells, but the filter qualified zero entities.
The prior verifier also allowed a plain entity count to stand in for table
record coverage. The workflow committed a worse revision and exposed approval.

The hardened workflow uses strict function arguments and retains Pydantic
validation. It freezes the first accepted requirement contract, evaluates a
candidate before replacing the existing plan, reports deterministic failures
with operation and field context, and checks completeness before approval.
Table layout applies the `table_min_text_width_factor` in drawing standards
to headings and cell values while preserving the requested dimensions and
source text. AutoCAD verifies measured text bounds and justification.

The controlled interactive run reached MCP validation. The model copied the
full original prompt into `requirements.0.text` and exceeded the 300-character
summary limit, then returned a prose clarification. The application was
updated to require a structured tool call, explicitly request short summaries,
and keep the full original prompt in the job snapshot. The exact failure has
an offline regression. This final change awaits a live verification run.

| Attempt | Input | Cached input | Output | API calls | Tool calls | Planning | Est. cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| JOB-20261202-145112-8aa5 | 137,652 | 123,008 | 4,754 | 19 | 21 | unavailable | unavailable |
| JOB-20261202-145457-b99d | 71,313 | 62,208 | 4,181 | 10 | 14 | 59.93 s | $0.016552 |
| JOB-20261202-150520-07af | 27,738 | 19,200 | 638 | 5 | 4 | 15.22 s | $0.006356 |

These attempts stopped at different stages. They do not measure the cost of a
successful live PC2 run.
