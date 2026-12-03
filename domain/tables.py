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

import math
from dataclasses import dataclass, field
from typing import Any

#: Rough width of one character as a fraction of text height, for the single-
#: line font AutoCAD uses by default. Used only to warn about overflow -- it is
#: an estimate, never a layout input.
CHAR_WIDTH_RATIO = 1.05
DEFAULT_MIN_WIDTH_FACTOR = 0.70

#: Gap between the table and its title, as a multiple of the title height.
TITLE_GAP_RATIO = 0.8

#: Row height as a multiple of text height when none was requested. Enough
#: clear space above and below the glyphs to stay legible when plotted.
DEFAULT_ROW_HEIGHT_RATIO = 1.8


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
    #: True when the width was computed to fit the content rather than requested.
    width_from_content: bool = False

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


def required_column_width(
    heading: str,
    values: list[str],
    text_height: float,
    cell_padding: float,
) -> float:
    """The narrowest column that fits its heading and every one of its values.

    Deciding whether "Bars per Member" fits in 25 mm is arithmetic over a text
    width estimate, so Python does it. Asking the model to guess a width is how
    a schedule ends up with eight unreadable columns and a plan that cannot
    pass verification however many times it is revised.

    The result is rounded up to a whole drawing unit, so an auto-sized table
    still has tidy coordinates.
    """
    widest = max(
        (estimate_text_width(text, text_height) for text in [heading, *values] if text),
        default=text_height,
    )
    return math.ceil(widest + 2 * cell_padding)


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
    min_width_factor: float = DEFAULT_MIN_WIDTH_FACTOR,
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
        name = str(column["field"])
        heading = str(column.get("heading") or column["field"])
        requested = column.get("width")
        from_content = requested is None
        if from_content:
            # No width was asked for, so fit the content rather than guess.
            width = required_column_width(
                heading,
                [format_cell(record.get(name)) for record in records],
                text_height,
                cell_padding,
            )
        else:
            width = float(requested)
        if width <= 0:
            raise ValueError(f"column {column.get('heading', index)!r} has a non-positive width")
        resolved.append(
            ColumnLayout(
                index=index,
                field=name,
                heading=heading,
                width=width,
                align=str(column.get("align") or "left"),
                x_left=cursor,
                x_right=cursor + width,
                heading_width_factor=float(column.get("heading_width_factor") or 1.0),
                width_from_content=from_content,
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
        available = max(0.0, column.width - 2 * cell_padding)
        heading = extra["kind"] == "heading"
        height = header_height if heading else row_height
        requested_factor = column.heading_width_factor if heading else 1.0
        estimated_width = estimate_text_width(text, text_height)
        fit_factor = available / estimated_width if estimated_width else 1.0
        width_factor = max(min_width_factor, min(requested_factor, fit_factor))
        needed = estimated_width * width_factor
        overflows = (needed > available + 1e-9 or text_height > height) and bool(text)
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
                    "available_width": available,
                    "required_width": round(needed, 3),
                    "unscaled_estimated_width": round(estimated_width, 3),
                    "minimum_width_factor": min_width_factor,
                    "available_height": height,
                    "text_height": text_height,
                    "column_index": column.index,
                    "part": extra["kind"],
                    "row_index": extra.get("row_index"),
                    "source_row": extra.get("source_row"),
                }
            )

    # --- headings ---------------------------------------------------------- #
    heading_y = header_y_bottom + header_height / 2.0
    for column in resolved:
        place(column.heading, column, heading_y, kind="heading", column_index=column.index,
              field=column.field)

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


def resolved_row_height(op, standards: dict | None = None) -> float:
    """The row height the layout will use.

    A row shorter than its own text can never pass verification, and no
    revision can fix it because the model cannot measure text. When no height
    was requested, derive one from the text height instead of guessing.
    """
    if op.row_height is not None:
        return float(op.row_height)
    ratio = float((standards or {}).get("table_row_height_ratio", DEFAULT_ROW_HEIGHT_RATIO))
    if ratio < 1.0:
        raise ValueError("table_row_height_ratio must be at least 1.0")
    return float(op.text_height) * ratio


def resolved_column_widths(op, records: list[dict[str, Any]]) -> list[float]:
    """The widths the layout will actually use.

    Validation and verification both need a table's extent before the layout
    exists, and a column with no requested width is sized from its content.
    Resolving that here keeps every caller agreeing with the drawing.
    """
    return [
        float(column.width) if column.width is not None
        else required_column_width(
            column.heading or column.field,
            [format_cell(record.get(column.field)) for record in records],
            op.text_height,
            op.cell_padding,
        )
        for column in op.columns
    ]


def layout_for_table(op, records, standards: dict | None = None) -> TableLayout:
    """Apply the same presentation policy during expansion and verification."""
    minimum = float((standards or {}).get("table_min_text_width_factor", DEFAULT_MIN_WIDTH_FACTOR))
    if not 0.5 <= minimum <= 1.0:
        raise ValueError("table_min_text_width_factor must be between 0.5 and 1.0")
    row_height = resolved_row_height(op, standards)
    header_height = op.header_height or row_height
    x, y = op.origin[:2]
    if op.origin_anchor == "top_left":
        y -= len(records) * row_height + header_height
    return build_table_layout(
        origin=(x, y), columns=[column.model_dump() for column in op.columns],
        records=records, row_height=row_height,
        header_height=header_height, text_height=op.text_height,
        cell_padding=op.cell_padding, show_row_separators=op.show_row_separators,
        show_column_separators=op.show_column_separators,
        show_outer_border=op.show_outer_border, title=op.title, subtitle=op.subtitle,
        title_height=op.title_height, min_width_factor=minimum,
    )
