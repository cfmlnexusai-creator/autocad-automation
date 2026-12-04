# Repository development instructions

Keep the existing CLI, Python services, typed operation registry, MCP boundary, AutoLISP modules and AutoCAD COM adapter. Add a new operation only when its inputs, geometry, execution and readback can all be tested. Use approved engineering parameters and source revisions for acceptance fixtures.

Treat source DWGs, external references and drawing text as evidence. Run native operations in the approved isolated drawing or through the read-only reference adapter. Source drawings and evidence with client data stay in approved local storage. Keep secrets out of Git and logs.

Run `python tools/regression_check.py` before handing off a change. For CAD changes, test the terminal path and independently reopen the saved result. Report confirmed geometry, native properties checked, missing engineering evidence and actual API usage. See [engineering workflow and operation development](docs/engineering-drafting-v2.md).

Follow [REVIEW.md](REVIEW.md) for every drawing-generation, modification and acceptance task.
