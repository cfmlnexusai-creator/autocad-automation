"""Deterministic table layout.

Pure geometry and text placement. No I/O, no CAD, no AI.

This module exists because the AI was previously forced to synthesise a table
one cell at a time: with only ``add_texts_from_data`` available -- which reads
its X and Y from dataset fields -- a schedule carrying no coordinates left the
model inventing fields like ``row_y`` and ``designation_x`` that do not exist.
An eight-row schedule became 86 operations and still failed.

Here the AI states the table's shape once and Python computes every line and
every cell position. Cell *values* are copied from the dataset verbatim, so
identifiers like ``"04"`` keep their leading zero.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

#: Rough width of one character as a fraction of text height, for the single-
#: line font AutoCAD uses by default. Used only to warn about overflow -- it is
#: an estimate, never a layout input.
CHAR_WIDTH_RATIO = 0.96

#: Gap between the table and its title, as a multiple of the title height.
TITLE_GAP_RATIO = 0.8


@dataclass
class ColumnLayout:
    """One resolved column: where it sits and how wide it is."""

    index: int
    field: str
    heading: str
    width: float
    align: str
    x_left: float
    x_right: float
    heading_width_factor: float

    def text_x(self, padding: float) -> float:
        if self.align == "left":
            return self.x_left + padding
        if self.align == "right":
            return self.x_right - padding
        return (self.x_left + self.x_right) / 2.0


@dataclass
class CellPlacement:
    """One piece of text to draw, and where it came from."""

    text: str
    x: float
    y: float
    align: str
    kind: str  # "heading" | "cell" | "title" | "subtitle"
    column_index: int | None = None
    row_index: int | None = None
    source_row: int | None = None
    field: str | None = None
    overflows: bool = False
    width_factor: float = 1.0
    bounds: tuple[float, float, float, float] | None = None


@dataclass
class TableLayout:
    """Everything needed to draw the table, already computed."""

    x_left: float
    x_right: float
    y_bottom: float
    y_top: float
    header_y_bottom: float
    columns: list[ColumnLayout]
    row_count: int
    row_height: float
    header_height: float
    horizontal_lines: list[tuple[float, float, float]] = field(default_factory=list)
    vertical_lines: list[tuple[float, float, float]] = field(default_factory=list)
    texts: list[CellPlacement] = field(default_factory=list)
    overflows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def width(self) -> float:
        return self.x_right - self.x_left

    @property
    def height(self) -> float:
        return self.y_top - self.y_bottom


def format_cell(value: Any) -> str:
    """Render a dataset value for display without changing it.

    A value read as text is emitted exactly as stored, so ``"04"`` stays
    ``"04"``. A float that is integral is shown without a trailing ``.0``
    because ``48.0`` bars is not what the source said; anything else keeps its
    value. Nothing is rounded, padded or substituted.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return repr(value)
    return str(value)


def estimate_text_width(text: str, height: float) -> float:
    return len(text) * height * CHAR_WIDTH_RATIO


def build_table_layout(
    *,
    origin: tuple[float, float],
    columns: list[dict[str, Any]],
    records: list[dict[str, Any]],
    row_height: float,
    header_height: float,
    text_height: float,
    cell_padding: float,
    show_row_separators: bool = True,
    show_column_separators: bool = True,
    show_outer_border: bool = True,
    title: str | None = None,
    subtitle: str | None = None,
    title_height: float | None = None,
) -> TableLayout:
    """Compute every line and every cell position for a table.

    The origin is the table's **lower-left corner**. Rows are laid out downward
    from the header, so the first record is the top row -- the reading order a
    schedule is expected to have.
    """
    if not columns:
        raise ValueError("a table needs at least one column")
    if row_height <= 0 or text_height <= 0 or header_height <= 0:
        raise ValueError("row height, header height and text height must be positive")

    x0, y0 = float(origin[0]), float(origin[1])
    row_count = len(records)

    resolved: list[ColumnLayout] = []
    cursor = x0
    for index, column in enumerate(columns):
        width = float(column["width"])
        if width <= 0:
            raise ValueError(f"column {column.get('heading', index)!r} has a non-positive width")
        resolved.append(
            ColumnLayout(
                index=index,
                field=str(column["field"]),
                heading=str(column.get("heading") or column["field"]),
                width=width,
                align=str(column.get("align") or "left"),
                x_left=cursor,
                x_right=cursor + width,
                heading_width_factor=float(column.get("heading_width_factor", 1.0)),
            )
        )
        cursor += width

    x_right = cursor
    body_height = row_height * row_count
    header_y_bottom = y0 + body_height
    y_top = header_y_bottom + header_height

    layout = TableLayout(
        x_left=x0,
        x_right=x_right,
        y_bottom=y0,
        y_top=y_top,
        header_y_bottom=header_y_bottom,
        columns=resolved,
        row_count=row_count,
        row_height=row_height,
        header_height=header_height,
    )

    # --- horizontal lines: top, under the header, between rows, bottom ---- #
    horizontals: list[float] = []
    if show_outer_border:
        horizontals.append(y_top)
        horizontals.append(y0)
    horizontals.append(header_y_bottom)
    if show_row_separators:
        for row in range(1, row_count):
            horizontals.append(header_y_bottom - row * row_height)
    for y in sorted(set(horizontals), reverse=True):
        layout.horizontal_lines.append((x0, x_right, y))

    # --- vertical lines: outer edges and column separators ---------------- #
    verticals: list[float] = []
    if show_outer_border:
        verticals.extend([x0, x_right])
    if show_column_separators:
        verticals.extend(column.x_right for column in resolved[:-1])
    for x in sorted(set(verticals)):
        layout.vertical_lines.append((x, y0, y_top))

    def place(text: str, column: ColumnLayout, y_centre: float, **extra) -> None:
        available = column.width - 2 * cell_padding
        heading = extra["kind"] == "heading"
        height = header_height if heading else row_height
        width_factor = column.heading_width_factor if heading else 1.0
        needed = estimate_text_width(text, text_height) * width_factor
        overflows = (needed > available or text_height > height) and bool(text)
        placement = CellPlacement(
            text=text,
            x=column.text_x(cell_padding),
            y=y_centre,
            align=column.align,
            overflows=overflows,
            width_factor=width_factor,
            bounds=(column.x_left, y_centre - height / 2,
                    column.x_right, y_centre + height / 2),
            **extra,
        )
        layout.texts.append(placement)
        if overflows:
            layout.overflows.append(
                {
                    "column": column.heading,
                    "field": column.field,
                    "text": text,
                    "column_width": column.width,
                    "estimated_text_width": round(needed, 1),
                    "row_index": extra.get("row_index"),
                    "source_row": extra.get("source_row"),
                }
            )

    # --- headings ---------------------------------------------------------- #
    heading_y = header_y_bottom + header_height / 2.0
    for column in resolved:
        place(column.heading, column, heading_y, kind="heading", column_index=column.index)

    # --- cells, first record at the top ------------------------------------ #
    for row_index, record in enumerate(records):
        y_centre = header_y_bottom - (row_index + 0.5) * row_height
        for column in resolved:
            place(
                format_cell(record.get(column.field)),
                column,
                y_centre,
                kind="cell",
                column_index=column.index,
                row_index=row_index,
                source_row=record.get("source_row"),
                field=column.field,
            )

    # --- title and subtitle, stacked above the table ------------------------ #
    height = title_height or text_height * 1.6
    y_cursor = y_top + height * TITLE_GAP_RATIO
    if subtitle:
        layout.texts.append(
            CellPlacement(
                text=subtitle, x=x0, y=y_cursor + height / 2.0, align="left", kind="subtitle"
            )
        )
        y_cursor += height * 1.8
    if title:
        layout.texts.append(
            CellPlacement(
                text=title, x=x0, y=y_cursor + height / 2.0, align="left", kind="title"
            )
        )

    return layout
