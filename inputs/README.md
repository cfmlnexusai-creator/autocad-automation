# Sample inputs

Every file here is a **synthetic example** written for this POC. None of it is a
client specification, and none of the dimensions are engineering data. They exist
to demonstrate that one engine handles unrelated *file shapes*, so they were made
deliberately dissimilar. They do not demonstrate that arbitrary drawing types are
supported: all three are composed from the same small operation set.

| File | Shape | What it exercises |
| --- | --- | --- |
| `poc1_column_schedule.xlsx` | Excel. Conventional headers (`Tag, X, Y, Width, Depth, Level`), three rows of project metadata above the header row. 20 columns on a 5 × 4 grid. | Header-row detection below a metadata block; data-driven rectangles and tags; grid axes derived by clustering the coordinates; requirement coverage by `distinct_values`. |
| `poc2_mechanical_plate.json` | JSON. A `plate` object of scalar dimensions plus a `holes` array of seven objects. | A non-tabular format presented as sheets; explicit geometry composed from stated requirements; data-driven circles sized from a `diameter` field; text scaled correctly for a 240 mm part rather than a building. |
| `poc3_equipment_layout.xlsx` | Excel. Unfamiliar headers (`Ref, Easting (m), Northing (m), Plan Width (m), …`) and positions in **metres**. | Interpreting headers with no shared vocabulary; a deterministic unit conversion (`scale: 1000`) chosen by the AI and applied by Python; mixing data-driven and explicit geometry. |
| `sample_columns.xlsx` | Excel. An earlier regular 5 × 4 column grid. | A second regular layout, kept for comparison. |
| `irregular_columns.xlsx` | Excel. Twelve columns in an L-shape with uneven bays and mixed sizes. | Proof that nothing assumes a regular grid: the same engine draws an irregular arrangement with no code change. |

## Using your own file

Drop it in this folder and look at it the way the engine does before planning:

```bash
python main.py inspect-input --input inputs/your_file.xlsx
```

That prints the sheets, the likely header row, any metadata above it, and a
profile of every column — header, inferred type, value range and sample values.
No schema is assumed and no column name is special; the AI reads this profile and
decides what each column means, and Python then extracts the values
deterministically.

Supported today: `.xlsx`, `.xlsm`, `.csv`, `.json`. PDF, images and existing DWG
are recognised and rejected with a "planned, not implemented" message rather than
appearing unsupported.
