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

from pydantic import BaseModel, ConfigDict, Field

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


class DrawRectangle(BaseOperation):
    type: Literal["draw_rectangle"]
    layer: str
    corner1: Point
    corner2: Point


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


class TableColumn(BaseModel):
    """One column of a data-driven table."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(description="Dataset field this column displays.")
    heading: str = Field(min_length=1, max_length=60)
    width: float = Field(gt=0, description="Column width in drawing units.")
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
    #: Lower-left corner of the table body.
    origin: Point
    columns: list[TableColumn] = Field(min_length=1, max_length=40)
    row_height: float = Field(gt=0)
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


Operation = Annotated[
    Union[
        CreateLayer,
        DrawLine,
        DrawPolyline,
        DrawRectangle,
        DrawCircle,
        DrawArc,
        AddText,
        AddDimension,
        DrawRectanglesFromData,
        DrawCirclesFromData,
        AddTextsFromData,
        DrawTableFromData,
    ],
    Field(discriminator="type"),
]

OPERATION_TYPES: tuple[type[BaseOperation], ...] = (
    CreateLayer,
    DrawLine,
    DrawPolyline,
    DrawRectangle,
    DrawCircle,
    DrawArc,
    AddText,
    AddDimension,
    DrawRectanglesFromData,
    DrawCirclesFromData,
    AddTextsFromData,
    DrawTableFromData,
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
        "add_texts_from_data",
        "draw_table_from_data",
    }
)

#: Operations whose field references are named per column rather than in
#: ``*_field`` attributes. Validation has to look inside them.
COLUMNAR_OPERATIONS = frozenset({"draw_table_from_data"})


def operation_schemas() -> dict[str, dict]:
    """JSON schema per operation type, served to the AI through MCP."""
    return {
        name: cls.model_json_schema()
        for name, cls in zip(SUPPORTED_OPERATIONS, OPERATION_TYPES)
    }
