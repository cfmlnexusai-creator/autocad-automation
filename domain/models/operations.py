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

from typing import Annotated, Any, Literal, Union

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


def _drop_repeated_closing_vertex(data: Any) -> Any:
    """Normalise a closed outline that lists its first vertex again at the end.

    That is how a closed boundary is written in most file formats, and it
    describes the same geometry, so it is normalised rather than refused. The
    final bulge goes with it: it belonged to the zero-length segment the
    repeat created.
    """
    if not isinstance(data, dict) or not data.get("closed"):
        return data
    points = data.get("points")
    if not isinstance(points, list) or len(points) < 3:
        return data
    first, last = points[0], points[-1]
    try:
        if tuple(first[:2]) != tuple(last[:2]):
            return data
    except (TypeError, IndexError):
        return data
    data = dict(data)
    data["points"] = points[:-1]
    bulges = data.get("bulges")
    if isinstance(bulges, list) and len(bulges) == len(points):
        data["bulges"] = bulges[:-1]
    return data


class DrawPolyline(BaseOperation):
    type: Literal["draw_polyline"]
    layer: str
    points: list[Point] = Field(min_length=2)
    closed: bool = False
    bulges: list[FiniteFloat] | None = Field(
        default=None, description="One signed tan(sweep/4) per segment, including closure if closed.")

    _normalise_closure = model_validator(mode="before")(
        staticmethod(_drop_repeated_closing_vertex)
    )

    @model_validator(mode="after")
    def check_bulges(self):
        if self.bulges is None:
            return self
        count = len(self.points) if self.closed else len(self.points) - 1
        if len(self.bulges) != count:
            raise ValueError(
                f"Expected {count} bulge values for {len(self.points)} "
                f"{'closed' if self.closed else 'open'} vertices, one per segment"
            )
        pairs = zip(self.points, self.points[1:] + self.points[:1]) if self.closed else zip(
            self.points, self.points[1:])
        repeated = [index for index, (start, end) in enumerate(pairs)
                    if start[:2] == end[:2]]
        if repeated:
            raise ValueError(
                "A polyline with bulges needs a non-zero segment between every "
                f"pair of consecutive vertices; segment(s) {repeated} have the "
                "same start and end. List each vertex once, and for a closed "
                "outline do not repeat the first vertex at the end"
            )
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


class DrawEllipse(BaseOperation):
    """An ellipse or elliptical arc.

    ``rotation`` turns the major axis counter-clockwise from +X, so the
    geometry is given the way a drawing describes it rather than as a vector.
    Leave the parameters at 0 and 360 for a full ellipse.
    """

    type: Literal["draw_ellipse"]
    layer: str
    center: Point
    major_axis_length: float = Field(gt=0, description="Full length of the major axis.")
    minor_axis_length: float = Field(gt=0, description="Full length of the minor axis.")
    rotation: float = Field(default=0.0, description="Degrees, counter-clockwise from +X.")
    start_param: float = 0.0
    end_param: float = 360.0

    @model_validator(mode="after")
    def check_axes(self):
        if self.minor_axis_length > self.major_axis_length:
            raise ValueError("the minor axis cannot be longer than the major axis")
        return self


class DrawPolygon(BaseOperation):
    """A regular polygon. Expands to one closed polyline with exact vertices."""

    type: Literal["draw_polygon"]
    layer: str
    center: Point
    sides: int = Field(ge=3, le=120)
    radius: float = Field(gt=0)
    radius_measures: Literal["to_vertex", "to_edge"] = Field(
        default="to_vertex",
        description=(
            "What `radius` is measured to. to_vertex: centre to a corner, so "
            "across-corners = 2 x radius. to_edge: centre to the middle of an "
            "edge, so ACROSS FLATS = 2 x radius -- this is the one to use for a "
            "stated across-flats size such as a nut or a machined boss. A "
            "hexagon 90 across flats is radius 45 with to_edge, NOT with "
            "to_vertex, which would make it 77.94 across flats."
        ),
    )
    rotation: float = Field(default=0.0, description="Degrees to the first vertex.")


class AddMText(BaseOperation):
    """A multi-line note. Line breaks in ``text`` become MTEXT paragraph breaks."""

    type: Literal["add_mtext"]
    layer: str
    position: Point
    text: str = Field(min_length=1, max_length=900)
    height: float = Field(gt=0)
    width: float = Field(
        default=0.0, ge=0,
        description="Wrapping width in drawing units. 0 means no wrapping.",
    )
    attachment: Literal[
        "top_left", "top_center", "top_right",
        "middle_left", "middle_center", "middle_right",
        "bottom_left", "bottom_center", "bottom_right",
    ] = "top_left"
    rotation: float = 0.0


class AddHatch(BaseOperation):
    """A hatch or solid fill inside a closed boundary.

    ``islands`` are closed boundaries subtracted from the fill -- a hole in a
    section, an opening in a wall. Python computes the area the fill should
    have and verification compares it with the area AutoCAD reports, so an
    unclosed boundary or an ignored island cannot pass.

    Every hole, slot, boss and opening that falls inside the boundary must be
    listed as an island. A fill laid over them claims solid material where the
    part has none.
    """

    type: Literal["add_hatch"]
    layer: str
    points: list[Point] = Field(min_length=3, max_length=500)
    islands: list[list[Point]] = Field(default_factory=list, max_length=50)
    island_operations: list[str] = Field(
        default_factory=list,
        max_length=50,
        description=(
            "Ids of earlier operations whose closed outlines are voids in this "
            "hatch. Use this for anything the engine places -- an array of bolt "
            "holes has no coordinates you could list, because they are computed "
            "during expansion. The outlines are resolved then and added to "
            "`islands`."
        ),
    )
    pattern: str = Field(
        default="ANSI31", min_length=1, max_length=34,
        description="A predefined AutoCAD pattern name, or SOLID for a solid fill.",
    )
    scale: float = Field(default=1.0, gt=0)
    angle: float = 0.0

    @model_validator(mode="after")
    def check_islands(self):
        for index, island in enumerate(self.islands):
            if len(island) < 3:
                raise ValueError(f"island {index} needs at least 3 points")
        return self


class AddRadialDimension(BaseOperation):
    """A radius or diameter dimension on a circular feature.

    The feature is given as a centre and a radius rather than by selecting an
    entity, and ``angle`` says where on the circle the leader attaches. Python
    computes that point exactly, so the dimension measures the stated size.

    ``center`` and ``radius`` must be those of the feature actually being
    dimensioned -- the particular hole, not the centre of the part it sits in.
    Use kind=diameter whenever the size being stated is a diameter: a diameter
    shown on a radius dimension reads as half the real size.
    """

    type: Literal["add_radial_dimension"]
    layer: str
    kind: Literal["radius", "diameter"] = "radius"
    center: Point
    radius: float = Field(gt=0)
    angle: float = Field(default=45.0, description="Degrees to the leader attachment point.")
    leader_length: float = Field(default=0.0, ge=0)
    text_height: float | None = Field(default=None, gt=0)


class AddAngularDimension(BaseOperation):
    """A three-point angular dimension between two legs meeting at a vertex."""

    type: Literal["add_angular_dimension"]
    layer: str
    vertex: Point
    point_1: Point
    point_2: Point
    text_point: Point = Field(description="Where the dimension arc and its text are placed.")
    text_height: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def check_legs(self):
        if self.point_1[:2] == self.vertex[:2] or self.point_2[:2] == self.vertex[:2]:
            raise ValueError("an angular dimension needs two legs away from the vertex")
        if self.point_1[:2] == self.point_2[:2]:
            raise ValueError("an angular dimension needs two distinct legs")
        return self


class AddOrdinateDimension(BaseOperation):
    """An X or Y ordinate dimension, measured from the drawing origin."""

    type: Literal["add_ordinate_dimension"]
    layer: str
    axis: Literal["x", "y"]
    feature: Point
    leader: Point = Field(description="Where the ordinate leader ends and the text sits.")
    text_height: float | None = Field(default=None, gt=0)


# --------------------------------------------------------------------------- #
# blocks -- reusable symbols with labelled slots
# --------------------------------------------------------------------------- #


class BlockLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: Literal["line"]
    start: Point
    end: Point


class BlockCircle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: Literal["circle"]
    center: Point
    radius: float = Field(gt=0)


class BlockArc(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: Literal["arc"]
    center: Point
    radius: float = Field(gt=0)
    start_angle: float
    end_angle: float


class BlockPolyline(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: Literal["polyline"]
    points: list[Point] = Field(min_length=2, max_length=200)
    closed: bool = False


class BlockText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item: Literal["text"]
    position: Point
    text: str = Field(min_length=1, max_length=120)
    height: float = Field(gt=0)
    rotation: float = 0.0


class BlockAttribute(BaseModel):
    """A labelled slot an insertion fills in -- a grid letter, a member mark."""

    model_config = ConfigDict(extra="forbid")
    item: Literal["attribute"]
    position: Point
    tag: str = Field(min_length=1, max_length=31, pattern=r"^[A-Za-z0-9_-]+$")
    prompt: str = Field(default="", max_length=120)
    default: str = Field(default="", max_length=120)
    height: float = Field(gt=0)


BlockItem = Annotated[
    Union[BlockLine, BlockCircle, BlockArc, BlockPolyline, BlockText, BlockAttribute],
    Field(discriminator="item"),
]


class DefineBlock(BaseOperation):
    """Define a reusable symbol. Creates no model-space entity by itself.

    Geometry inside a definition is positioned relative to the insertion point
    and takes the layer of the insertion, which is the drafting convention for
    symbols. Redefining an existing block would change every insertion already
    placed, so an existing definition is left as it is.
    """

    type: Literal["define_block"]
    name: str = Field(min_length=1, max_length=63, pattern=r"^[A-Za-z0-9_$-]+$")
    items: list[BlockItem] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def check_tags(self):
        tags = [item.tag.upper() for item in self.items if isinstance(item, BlockAttribute)]
        if len(tags) != len(set(tags)):
            raise ValueError("attribute tags within a block must be distinct")
        return self


class BlockAttributeValue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tag: str = Field(min_length=1, max_length=31)
    value: str = Field(min_length=1, max_length=240)


class InsertBlock(BaseOperation):
    type: Literal["insert_block"]
    layer: str
    name: str = Field(min_length=1, max_length=63)
    position: Point
    x_scale: float = Field(default=1.0, gt=0)
    y_scale: float = Field(default=1.0, gt=0)
    rotation: float = 0.0
    attributes: list[BlockAttributeValue] = Field(default_factory=list, max_length=40)


class InsertBlocksFromData(BaseOperation):
    """One insertion per record -- grid bubbles, column tags, equipment symbols."""

    type: Literal["insert_blocks_from_data"]
    layer: str
    name: str = Field(min_length=1, max_length=63)
    dataset: str
    x_field: str
    y_field: str
    rotation_field: str | None = None
    rotation: float = 0.0
    scale: float = Field(default=1.0, gt=0)
    #: Block attribute tag -> dataset field whose value fills it. The cap is a
    #: validator rather than a schema constraint: the OpenAI strict function
    #: schema rejects maxProperties outright, which made the whole plan tool
    #: undefinable and took every operation with it.
    attribute_fields: dict[str, str] = Field(default_factory=dict)
    dx: float = 0.0
    dy: float = 0.0

    @model_validator(mode="after")
    def check_attribute_fields(self):
        if len(self.attribute_fields) > 40:
            raise ValueError("at most 40 block attributes may be filled from data")
        return self


# --------------------------------------------------------------------------- #
# repeated geometry
# --------------------------------------------------------------------------- #


class RectangularPlacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: Literal["rectangular"]
    rows: int = Field(ge=1, le=500)
    columns: int = Field(ge=1, le=500)
    row_spacing: float = 0.0
    column_spacing: float = 0.0


class PolarPlacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: Literal["polar"]
    center: Point
    count: int = Field(ge=1, le=500)
    fill_angle: float = Field(default=360.0, description="Total sweep in degrees.")
    rotate_items: bool = Field(
        default=True, description="Turn each copy to follow the sweep."
    )


class PathPlacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: Literal["path"]
    points: list[Point] = Field(min_length=2, max_length=200)
    count: int = Field(ge=1, le=500)
    include_ends: bool = True


Placement = Annotated[
    Union[RectangularPlacement, PolarPlacement, PathPlacement],
    Field(discriminator="pattern"),
]


class ShapePolyline(BaseModel):
    """A connected path, with optional per-segment bulges for bends and hooks."""

    model_config = ConfigDict(extra="forbid")
    shape: Literal["polyline"]
    points: list[Point] = Field(min_length=2, max_length=200)
    closed: bool = False
    bulges: list[FiniteFloat] | None = None

    _normalise_closure = model_validator(mode="before")(
        staticmethod(_drop_repeated_closing_vertex)
    )


class ShapeCircle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shape: Literal["circle"]
    center: Point
    radius: float = Field(gt=0)


class ShapeText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shape: Literal["text"]
    position: Point
    text: str = Field(min_length=1, max_length=120)
    height: float = Field(gt=0)
    justify: Justify = "center"


class ShapeBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shape: Literal["block"]
    name: str = Field(min_length=1, max_length=63)
    position: Point
    scale: float = Field(default=1.0, gt=0)


ArrayShape = Annotated[
    Union[ShapePolyline, ShapeCircle, ShapeText, ShapeBlock],
    Field(discriminator="shape"),
]


class ArrayPattern(BaseOperation):
    """Repeat one shape across a rectangular, polar or path distribution.

    This is how repeated engineering components are drawn -- a bar set at a
    spacing, a bolt circle, a row of piles, stiffeners along a web. Python
    computes every placement, so the model states the rule and never the
    individual coordinates. The shape is drawn at the first placement, so a
    single-item array is just the shape on its own.
    """

    type: Literal["array_pattern"]
    layer: str
    shape: ArrayShape
    placement: Placement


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
        DrawEllipse,
        DrawPolygon,
        AddMText,
        AddHatch,
        AddRadialDimension,
        AddAngularDimension,
        AddOrdinateDimension,
        DefineBlock,
        InsertBlock,
        InsertBlocksFromData,
        ArrayPattern,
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
    DrawEllipse,
    DrawPolygon,
    AddMText,
    AddHatch,
    AddRadialDimension,
    AddAngularDimension,
    AddOrdinateDimension,
    DefineBlock,
    InsertBlock,
    InsertBlocksFromData,
    ArrayPattern,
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
        "insert_blocks_from_data",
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
    "draw_ellipse": frozenset({"draw_ellipse"}),
    "draw_polygon": frozenset({"draw_polyline"}),
    "add_mtext": frozenset({"add_mtext"}),
    "add_hatch": frozenset({"add_hatch"}),
    "add_radial_dimension": frozenset({"add_radial_dimension"}),
    "add_angular_dimension": frozenset({"add_angular_dimension"}),
    "add_ordinate_dimension": frozenset({"add_ordinate_dimension"}),
    "define_block": frozenset({"define_block"}),
    "insert_block": frozenset({"insert_block"}),
    "insert_blocks_from_data": frozenset({"insert_block"}),
    # One array draws many copies of one shape, and which primitive that is
    # depends on the shape. Declaring every possibility keeps a coverage filter
    # from being aliased to a kind this array does not actually produce.
    "array_pattern": frozenset({
        "draw_polyline", "draw_circle", "add_text", "insert_block",
    }),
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
