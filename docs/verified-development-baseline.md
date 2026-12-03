# Verified development baseline

Git checkpoint: `f972b08` (Checkpoint verified AutoCAD acceptance baseline).
To recover the code without changing the current working directory, run
`git worktree add --detach ../autocad-verified-baseline f972b08`.

| Component | Version |
| --- | --- |
| Python | 3.13.3 |
| MCP | 1.26.0 |
| OpenAI Python client | 3.60.0 |
| Pydantic | 2.12.5 |
| Pydantic Settings | 2.15.0 |
| openpyxl | 3.1.5 |
| pywin32 | 311 |
| AutoCAD | 2024 |

The checkpoint covers the 226-check and 12-verified-DWG baseline. Local
acceptance evidence resides in
`outputs/acceptance/ACCEPTANCE-20261203-083152-2de3/SOURCE-VERIFIED-20261203-090059-95df/`.
The checksum manifest in `outputs/client-view-investigation/baseline-dwg-checksums.json`
identifies the 12 saved drawings. Keep these outside Git.

The accepted live PC2 request, including its exact prompt and input path, is
recorded locally in `outputs/JOB-20261203-070145-50e7/user_requirements.json`.
Recover the input and acceptance artifacts from local storage alongside the Git
checkpoint. Credentials and original client material are intentionally held in
local storage.
