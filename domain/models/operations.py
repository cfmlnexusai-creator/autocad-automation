"""The CAD capability vocabulary the AI composes drawings from.

This is a discriminated union, so adding a capability means adding one class
here, one entry in the execution registry and one AutoLISP function. No other
part of the application changes -- in particular, nothing here knows or cares
whether the finished drawing is a column layout, a machined plate or anything
else.

Two families of operation exist:

* **Explicit** operations carry their own geometry. The AI uses these when the
  geometry comes from the user's stated requirements.
* **``*_from_data``** operations carry a dataset name and field names instead of
  coordinates. Python expands them row by row from the normalised input data, so
  a 200-column layout costs the model a handful of tokens and every coordinate
  comes from the client's file rather than from the model.
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from domain.models.common import Justify, OperationSource, Point


class BaseOperation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[A-Za-z0-9_.\-]{1,40}$")
    depends_on: list[str] = Field(default_factory=list)
    source: OperationSource | None = None
    comment: str | None = Field(default=None, max_length=300)
    #: Requirement ids this operation exists to satisfy. Checked, not trusted.
    satisfies: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------- #
# explicit geometry
# --------------------------------------------------------------------------- #


class CreateLayer(BaseOperation):
    type: Literal["create_layer"]
    name: str = Field(min_length=1, max_length=31)
    color: int = Field(default=7, ge=1, le=255)
    linetype: str = "Continuous"


class DrawLine(BaseOperation):
    type: Literal["draw_line"]
    layer: str
    start: Point
    end: Point


class DrawPolyline(BaseOperation):
    type: Literal["draw_polyline"]
    layer: str
    points: list[Point] = Field(min_length=2)
    closed: bool = False
    bulges: list[FiniteFloat] | None = Field(
        default=None, description="One signed tan(sweep/4) per segment, including closure if closed.")

    @model_validator(mode="after")
    def check_bulges(self):
        if self.bulges is None:
            return self
        count = len(self.points) if self.closed else len(self.points) - 1
        if len(self.bulges) != count:
            raise ValueError(f"Expected {count} bulge values")
        pairs = zip(self.points, self.points[1:] + self.points[:1]) if self.closed else zip(
            self.points, self.points[1:])
        if any(start[:2] == end[:2] for start, end in pairs):
            raise ValueError("A polyline with bulges requires distinct endpoints on each segment")
        return self


class DrawRectangle(BaseOperation):
    type: Literal["draw_rectangle"]
    layer: str
    corner1: Point
    corner2: Point


class AddLeader(BaseOperation):
    type: Literal["add_leader"]
    layer: str
    points: list[Point] = Field(min_length=2, max_length=16)


class DrawCircle(BaseOperation):
    type: Literal["draw_circle"]
    layer: str
    center: Point
    radius: float = Field(gt=0)


class DrawArc(BaseOperation):
    type: Literal["draw_arc"]
    layer: str
    center: Point
    radius: float = Field(gt=0)
    start_angle: float = Field(description="Degrees, counter-clockwise from +X.")
    end_angle: float


class AddText(BaseOperation):
    type: Literal["add_text"]
    layer: str
    position: Point
    text: str = Field(min_length=1, max_length=256)
    height: float = Field(gt=0)
    rotation: float = 0.0
    justify: Justify = "center"


class AddDimension(BaseOperation):
    type: Literal["add_dimension"]
    layer: str
    kind: Literal["linear_horizontal", "linear_vertical", "aligned"] = "aligned"
    start: Point
    end: Point
    dim_line: Point = Field(description="A point the dimension line passes through.")
    text_height: float | None = Field(default=None, gt=0)


# --------------------------------------------------------------------------- #
# data-driven batches -- geometry comes from the client's file
# --------------------------------------------------------------------------- #


class DrawRectanglesFromData(BaseOperation):
    type: Literal["draw_rectangles_from_data"]
    layer: str
    dataset: str
    x_field: str
    y_field: str
    width_field: str
    height_field: str
    anchor: Literal["center", "corner"] = "center"


class DrawCirclesFromData(BaseOperation):
    type: Literal["draw_circles_from_data"]
    layer: str
    dataset: str
    x_field: str
    y_field: str
    radius_field: str | None = None
    diameter_field: str | None = None
    radius: float | None = Field(default=None, gt=0, description="Constant radius.")


class DrawLinesFromData(BaseOperation):
    """One line per record, with each ordinate read from data or fixed explicitly.

    A column layout needs a grid line per axis, a keyplan needs its reference
    axes, a section needs its level lines. Without this the only route was one
    explicit draw_line per line, so a twenty-column layout cost the model nine
    hand-written operations -- or, as happened on the poc1 sample, a sprawl of
    derived datasets looking for a data-driven route that did not exist.
    """

    type: Literal["draw_lines_from_data"]
    layer: str
    dataset: str
    x1_field: str | None = None
    y1_field: str | None = None
    x2_field: str | None = None
    y2_field: str | None = None
    x1: FiniteFloat | None = None
    y1: FiniteFloat | None = None
    x2: FiniteFloat | None = None
    y2: FiniteFloat | None = None

    @model_validator(mode="after")
    def verify_endpoint_sources(self):
        fields = []
        for axis in ("x1", "y1", "x2", "y2"):
            name = getattr(self, f"{axis}_field")
            value = getattr(self, axis)
            if (name is None) == (value is None):
                raise ValueError(f"Provide exactly one of {axis}_field or {axis}")
            fields.append(name)
        if not any(fields):
            raise ValueError("At least one ordinate must come from a dataset field")
        return self


class DrawGridFromData(BaseOperation):
    """One line at each distinct source grid coordinate, spanning the other source axis."""

    type: Literal["draw_grid_from_data"]
    layer: str
    dataset: str
    x_field: str
    y_field: str
    axis: Literal["x", "y", "both"] = "both"
    tolerance: float = Field(default=0.0, ge=0)
    extension: float = Field(default=0.0, ge=0, allow_inf_nan=False,
                             description="Extra length beyond each perpendicular source extent.")


class TableColumn(BaseModel):
    """One column of a data-driven table."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(description="Dataset field this column displays.")
    heading: str = Field(min_length=1, max_length=60)
    width: float | None = Field(
        default=None, gt=0,
        description=(
            "Column width in drawing units. Give it only when the user asked "
            "for a specific width; leave it null and Python sizes the column to "
            "fit its heading and every value it has to display."
        ),
    )
    align: Justify = "left"
    heading_width_factor: float = Field(default=1.0, ge=0.5, le=1.0)


class DrawTableFromData(BaseOperation):
    """A whole table as one operation.

    The dataset supplies the values; Python computes every border, every
    heading position and every cell position. Use this for any schedule or
    tabular output -- never assemble a table from individual add_text
    operations, and never expect a schedule dataset to contain coordinates.
    """

    type: Literal["draw_table_from_data"]
    dataset: str
    #: Corner of the table grid selected by origin_anchor.
    origin: Point
    origin_anchor: Literal["bottom_left", "top_left"] = "bottom_left"
    columns: list[TableColumn] = Field(min_length=1, max_length=40)
    row_height: float | None = Field(
        default=None, gt=0,
        description=(
            "Row height in drawing units. Give it only when the user asked for "
            "one; leave it null and Python sizes the row so the text fits and "
            "stays readable."
        ),
    )
    text_height: float = Field(gt=0)
    header_height: float | None = Field(default=None, gt=0)
    cell_padding: float = Field(default=0.0, ge=0)
    #: Layer for the table rules. Cell and heading text use layer_text.
    layer: str
    layer_text: str | None = None
    layer_title: str | None = None
    title: str | None = Field(default=None, max_length=120)
    subtitle: str | None = Field(default=None, max_length=120)
    title_height: float | None = Field(default=None, gt=0)
    show_outer_border: bool = True
    show_row_separators: bool = True
    show_column_separators: bool = True
    max_rows: int | None = Field(
        default=None, gt=0,
        description="Cap on rows drawn. Omit to include every record; omitting rows "
                    "from a schedule is normally wrong.",
    )


class AddTextsFromData(BaseOperation):
    type: Literal["add_texts_from_data"]
    layer: str
    dataset: str
    x_field: str
    y_field: str
    text_field: str
    height: float = Field(gt=0)
    dx: float = Field(default=0.0, description="Offset from the record position.")
    dy: float = 0.0
    justify: Justify = "center"


class DrawPileCapDetail(BaseOperation):
    """Generate every view and annotation in one prepared pile-cap dataset."""
    type: Literal["draw_pile_cap_detail"]
    dataset: str


Operation = Annotated[
    Union[
        CreateLayer,
        DrawLine,
        DrawPolyline,
        DrawRectangle,
        AddLeader,
        DrawCircle,
        DrawArc,
        AddText,
        AddDimension,
        DrawRectanglesFromData,
        DrawCirclesFromData,
        DrawLinesFromData,
        DrawGridFromData,
        AddTextsFromData,
        DrawTableFromData,
        DrawPileCapDetail,
    ],
    Field(discriminator="type"),
]

OPERATION_TYPES: tuple[type[BaseOperation], ...] = (
    CreateLayer,
    DrawLine,
    DrawPolyline,
    DrawRectangle,
    AddLeader,
    DrawCircle,
    DrawArc,
    AddText,
    AddDimension,
    DrawRectanglesFromData,
    DrawCirclesFromData,
    DrawLinesFromData,
    DrawGridFromData,
    AddTextsFromData,
    DrawTableFromData,
    DrawPileCapDetail,
)

SUPPORTED_OPERATIONS: tuple[str, ...] = tuple(
    cls.model_fields["type"].annotation.__args__[0]  # type: ignore[union-attr]
    for cls in OPERATION_TYPES
)

#: Operations whose geometry is expanded from a normalised dataset.
DATA_DRIVEN_OPERATIONS = frozenset(
    {
        "draw_rectangles_from_data",
        "draw_circles_from_data",
        "draw_lines_from_data",
        "draw_grid_from_data",
        "add_texts_from_data",
        "draw_table_from_data",
        "draw_pile_cap_detail",
    }
)

#: Operations whose field references are named per column rather than in
#: ``*_field`` attributes. Validation has to look inside them.
COLUMNAR_OPERATIONS = frozenset({"draw_table_from_data"})

#: The primitive kinds each operation expands into. Declared here so that
#: anything reasoning about "what does this operation produce" agrees with the
#: expander, and so a coverage filter can never be aliased to one primitive of
#: an operation that produces several: a table becomes both rules and text, and
#: counting only its text would hide every missing border.
#: ``tools/regression_check.py`` checks these against what expansion emits.
PRIMITIVE_KINDS_BY_OPERATION: dict[str, frozenset[str]] = {
    "create_layer": frozenset({"create_layer"}),
    "draw_line": frozenset({"draw_line"}),
    "draw_polyline": frozenset({"draw_polyline"}),
    "draw_rectangle": frozenset({"draw_rectangle"}),
    "add_leader": frozenset({"add_leader"}),
    "draw_circle": frozenset({"draw_circle"}),
    "draw_arc": frozenset({"draw_arc"}),
    "add_text": frozenset({"add_text"}),
    "add_dimension": frozenset({"add_dimension"}),
    "draw_rectangles_from_data": frozenset({"draw_rectangle"}),
    "draw_circles_from_data": frozenset({"draw_circle"}),
    "draw_lines_from_data": frozenset({"draw_line"}),
    "draw_grid_from_data": frozenset({"draw_line"}),
    "add_texts_from_data": frozenset({"add_text"}),
    "draw_table_from_data": frozenset({"draw_line", "add_text"}),
    "draw_pile_cap_detail": frozenset({
        "create_layer", "draw_line", "draw_rectangle", "draw_polyline",
        "draw_circle", "add_text", "add_leader", "add_dimension",
    }),
}

#: Operations that expand into exactly one primitive kind. Only these have an
#: unambiguous primitive to be named by, so only these may be used as an alias
#: for one.
SINGLE_PRIMITIVE_OPERATIONS: dict[str, str] = {
    name: next(iter(kinds))
    for name, kinds in PRIMITIVE_KINDS_BY_OPERATION.items()
    if len(kinds) == 1
}


def operation_schemas() -> dict[str, dict]:
    """JSON schema per operation type, served to the AI through MCP."""
    return {
        name: cls.model_json_schema()
        for name, cls in zip(SUPPORTED_OPERATIONS, OPERATION_TYPES)
    }
