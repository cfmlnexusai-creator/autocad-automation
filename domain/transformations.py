"""Registered dataset transformations. Each retained record keeps its source row."""

from __future__ import annotations

import math
import operator
import re
from collections import Counter
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from domain.models import FieldMapping, NormalizedDataset
from infrastructure.files.base import as_number


class Transform(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Fields(Transform):
    type: Literal["select", "sort", "group", "distinct"]
    fields: list[str] = Field(min_length=1)


class Filter(Transform):
    type: Literal["filter"]
    field: str
    operator: Literal["eq", "ne", "lt", "le", "gt", "ge"]
    value: str | int | FiniteFloat | None


class Index(Transform):
    type: Literal["index"]
    output: str
    start: int = 0


class Calculate(Transform):
    type: Literal["calculate"]
    field: str
    output: str
    operator: Literal["add", "subtract", "multiply", "divide"]
    value: FiniteFloat
    presentation: bool = True


class Cast(Transform):
    """Re-read a field as a number or as text.

    A key/value metadata sheet has one mixed column: ``plate.width`` is 240 and
    ``part_number`` is "MP-07". It can only be normalised as text, so once a
    filter has narrowed it to the numeric keys there was no way to use the
    value as a dimension -- ``calculate`` answered "Field 'value' must be
    numeric" however many times it was asked. This closes that gap without
    letting anything be guessed: a value that cannot be read as a number is an
    error naming the row, never a default.
    """

    type: Literal["cast"]
    field: str
    to: Literal["number", "text"]
    output: str | None = Field(
        default=None,
        description="New field name. Omit to re-read the field in place.",
    )


class Grid(Transform):
    type: Literal["grid"]
    x_output: str
    y_output: str
    columns: int = Field(gt=0)
    x_origin: FiniteFloat = 0
    y_origin: FiniteFloat = 0
    x_step: FiniteFloat
    y_step: FiniteFloat


Transformation = Annotated[Fields | Filter | Index | Calculate | Cast | Grid,
                           Field(discriminator="type")]
#: A value whose leading zero carries meaning: "04", "007". Reading it as a
#: number would silently change it, so a cast to number refuses it.
_ZERO_PADDED = re.compile(r"^-?0\d")

_COMPARE = {"eq": operator.eq, "ne": operator.ne, "lt": operator.lt,
            "le": operator.le, "gt": operator.gt, "ge": operator.ge}
_ARITHMETIC = {"add": operator.add, "subtract": operator.sub,
               "multiply": operator.mul, "divide": operator.truediv}


def transform_dataset(source: NormalizedDataset, name: str,
                      steps: list[Transformation]) -> NormalizedDataset:
    fields = {field.field: field for field in source.fields}
    records = [dict(record) for record in source.records]
    presentation = set(source.presentation_fields)

    def add_field(output: str, is_presentation: bool = True) -> None:
        if output in fields or output == "source_row":
            raise ValueError(f"Output field {output!r} already exists.")
        fields[output] = FieldMapping(field=output)
        if is_presentation:
            presentation.add(output)

    for step in steps:
        referenced = step.fields if isinstance(step, Fields) else (
            [step.field] if isinstance(step, (Filter, Calculate, Cast)) else []
        )
        unknown = set(referenced) - fields.keys()
        if unknown:
            raise ValueError(f"Unknown fields {sorted(unknown)}. Available fields {list(fields)}.")
        if isinstance(step, Fields):
            if step.type == "select":
                fields = {key: fields[key] for key in step.fields}
                records = [{"source_row": row["source_row"],
                            **{key: row.get(key) for key in fields}} for row in records]
            elif step.type == "distinct":
                seen = set()
                retained = []
                for row in records:
                    key = tuple(row.get(field) for field in step.fields)
                    if key not in seen:
                        seen.add(key)
                        retained.append(row)
                records = retained
            else:
                # A stable sort puts equal keys together while preserving their input order.
                records.sort(key=lambda row: tuple(
                    (row.get(field) is None, row.get(field)) for field in step.fields
                ))
        elif isinstance(step, Filter):
            compare = _COMPARE[step.operator]
            if step.operator in ("eq", "ne"):
                records = [row for row in records if compare(row.get(step.field), step.value)]
            elif step.value is None:
                raise ValueError("An ordered comparison requires a non-null comparison value.")
            else:
                records = [row for row in records if row.get(step.field) is not None
                           and compare(row[step.field], step.value)]
        elif isinstance(step, Index):
            add_field(step.output)
            for index, row in enumerate(records, start=step.start):
                row[step.output] = index
        elif isinstance(step, Grid):
            add_field(step.x_output)
            add_field(step.y_output)
            for index, row in enumerate(records):
                y_index, x_index = divmod(index, step.columns)
                row[step.x_output] = step.x_origin + x_index * step.x_step
                row[step.y_output] = step.y_origin + y_index * step.y_step
        elif isinstance(step, Cast):
            target = step.output or step.field
            if step.to == "number" and fields[step.field].role == "identifier":
                # "04" is a bar mark, not the number four. An identifier read as
                # a number loses the leading zero that distinguishes it, and the
                # whole point of source-value preservation is that it does not.
                raise ValueError(
                    f"Field {step.field!r} is an identifier, so it must not be cast to a "
                    "number: that would drop leading zeros and change the value. Cast a "
                    "dimension or quantity instead, or map the field as a number at "
                    "normalization time if it really is one."
                )
            if step.output:
                add_field(step.output, step.to == "number")
            for row in records:
                value = row.get(step.field)
                if step.to == "number":
                    text = "" if value is None else str(value).strip()
                    if _ZERO_PADDED.match(text):
                        raise ValueError(
                            f"Source row {row['source_row']}: {step.field!r} is {value!r}, "
                            "which is zero-padded. Reading it as a number would drop the "
                            "leading zero and change the value, so it is refused. Keep it "
                            "as text, or cast a different field."
                        )
                    number = as_number(value)
                    if number is None:
                        raise ValueError(
                            f"Source row {row['source_row']}: {step.field!r} is "
                            f"{value!r}, which cannot be read as a number. Filter the "
                            "non-numeric rows out before casting."
                        )
                    row[target] = number
                else:
                    row[target] = "" if value is None else str(value)
            fields[target] = fields[target].model_copy(update={"kind": step.to})
            if step.to == "text":
                presentation.discard(target)

        elif isinstance(step, Calculate):
            if fields[step.field].kind != "number":
                raise ValueError(f"Field {step.field!r} must be numeric.")
            if step.operator == "divide" and step.value == 0:
                raise ValueError("Division by zero.")
            add_field(step.output, step.presentation or step.field in presentation)
            calculate = _ARITHMETIC[step.operator]
            for row in records:
                value = row.get(step.field)
                if value is None:
                    raise ValueError(f"Source row {row['source_row']} has no {step.field!r} value.")
                row[step.output] = calculate(value, step.value)

    for field in presentation & fields.keys():
        if any(not math.isfinite(row[field]) for row in records):
            raise ValueError(f"Presentation field {field!r} contains a non-finite value.")
    omitted = {row["source_row"] for row in source.records} - {
        row["source_row"] for row in records
    }
    duplicates = {}
    for field in fields.values():
        if field.role == "identifier":
            counts = Counter(str(row[field.field]) for row in records if row[field.field] is not None)
            repeated = sorted(value for value, count in counts.items() if count > 1)
            if repeated:
                duplicates[field.field] = repeated[:20]
    # Raw source cells follow the records they belong to, so a filtered or
    # reordered dataset can still be checked against the original file.
    raw_by_row = {row["source_row"]: row for row in source.raw_records}
    raw_records = [raw_by_row[row["source_row"]] for row in records
                   if row["source_row"] in raw_by_row]
    result = source.model_dump()
    result.update(
        name=name, fields=list(fields.values()), records=records,
        raw_records=raw_records,
        duplicate_identifiers=duplicates,
        conversions={key: value for key, value in source.conversions.items() if key in fields},
        excluded_source_rows=sorted(set(source.excluded_source_rows) | omitted),
        presentation_fields=sorted(presentation & fields.keys()),
        transformations=[*source.transformations, *(step.model_dump() for step in steps)],
    )
    return NormalizedDataset.model_validate(result)
