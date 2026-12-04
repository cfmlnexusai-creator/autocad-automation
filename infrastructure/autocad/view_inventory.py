"""Independent required annotation strings and dimension measurements for a view."""
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat
from domain.exceptions import DrawingValidationError


class ViewInventory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: str = Field(min_length=1)
    required_text: list[str] = Field(min_length=1)
    required_dimensions_mm: list[FiniteFloat] = Field(min_length=1)


def compare_inventory(path: Path, native):
    try:
        inventory = ViewInventory.model_validate_json(path.read_bytes())
    except (OSError, ValueError) as error:
        raise DrawingValidationError(f"Cannot read view inventory {path}: {error}") from error

    def normalized(text):
        return re.sub(r"[\s\u2010-\u2014-]+", "", text).casefold()

    labels = {normalized(e["geometry"]["TextString"]) for e in native["model_space"]
              if e["type"] in ("AcDbText", "AcDbMText") and "TextString" in e["geometry"]}
    measurements = [e["geometry"]["Measurement"] for e in native["model_space"]
                    if e["type"] in ("AcDbRotatedDimension","AcDbAlignedDimension") and "Measurement" in e["geometry"]]
    missing_text = [t for t in inventory.required_text if normalized(t) not in labels]
    missing_dims = []
    for dim in inventory.required_dimensions_mm:
        match = next((i for i,v in enumerate(measurements) if abs(dim-v)<=0.001),None)
        if match is None:
            missing_dims.append(dim)
        else:
            measurements.pop(match)
    return {"passed":native["insunits"]==4 and not missing_dims and not missing_text,
            "reference":inventory.reference,"insunits":native["insunits"],
            "missing_dimension_values_mm":missing_dims,"missing_annotation_text":missing_text}
