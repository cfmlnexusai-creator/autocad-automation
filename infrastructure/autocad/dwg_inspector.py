"""Read native DWG entities through AutoCAD without saving the document."""

from collections import Counter
from pathlib import Path

from config.settings import Settings
from domain.exceptions import AutoCADConnectionError
from infrastructure.autocad.connection import AutoCadConnection
from infrastructure.autocad.execution_lock import cad_execution


_PROPERTIES = {
    "AcDbLine": ("StartPoint", "EndPoint"),
    "AcDbPolyline": ("Coordinates", "Closed", "Elevation", "Normal"),
    "AcDb2dPolyline": ("Coordinates", "Closed", "Elevation", "Normal"),
    "AcDb3dPolyline": ("Coordinates", "Closed"),
    "AcDbCircle": ("Center", "Radius", "Normal"),
    "AcDbArc": ("Center", "Radius", "StartAngle", "EndAngle", "Normal"),
    "AcDbText": ("TextString", "InsertionPoint", "TextAlignmentPoint",
                 "Height", "Rotation", "Alignment", "StyleName", "ScaleFactor"),
    "AcDbMText": ("TextString", "InsertionPoint", "Height", "Rotation",
                  "Width", "AttachmentPoint", "StyleName"),
    "AcDbBlockReference": ("Name", "EffectiveName", "InsertionPoint", "Rotation",
                           "XScaleFactor", "YScaleFactor", "ZScaleFactor", "Normal"),
    "AcDbHatch": ("PatternName", "PatternAngle", "PatternScale", "NumberOfLoops",
                  "AssociativeHatch", "Elevation", "Normal"),
}


def _entity(entity, unsupported):
    from win32com.client import Dispatch

    # AutoCAD enumerates IAcadEntity. Redispatch to its concrete COM interface.
    entity = Dispatch(entity._oleobj_)
    kind = entity.ObjectName
    names = _PROPERTIES.get(kind)
    if kind.endswith("Dimension"):
        names = ("Measurement", "TextOverride", "TextPosition", "StyleName",
                 "ExtLine1Point", "ExtLine2Point", "Center", "Rotation")
    geometry = {}
    unreadable = []
    for name in names or ():
        try:
            geometry[name] = getattr(entity, name)
        except Exception:
            unreadable.append(name)
    if names is None:
        unsupported[kind] += 1
    if kind in ("AcDbText", "AcDbMText"):
        try:
            geometry["BoundingBox"] = entity.GetBoundingBox()
        except Exception:
            unreadable.append("BoundingBox")
    if kind in ("AcDbPolyline", "AcDb2dPolyline") and "Coordinates" in geometry:
        stride = 2 if kind == "AcDbPolyline" else 3
        count = len(geometry["Coordinates"]) // stride
        try:
            geometry["Bulges"] = [
                entity.GetBulge(i) for i in range(count if geometry.get("Closed") else count - 1)
            ]
        except Exception:
            unreadable.append("Bulges")
    if kind == "AcDbBlockReference":
        geometry["Attributes"] = []
        for method in ("GetAttributes", "GetConstantAttributes"):
            try:
                for attribute in getattr(entity, method)() or ():
                    attribute = Dispatch(attribute._oleobj_)
                    geometry["Attributes"].append({
                        "handle": attribute.Handle, "tag": attribute.TagString,
                        "text": attribute.TextString, "position": attribute.InsertionPoint,
                        "constant": method == "GetConstantAttributes",
                    })
            except Exception:
                unreadable.append(method)
    return {"handle": entity.Handle, "type": kind, "layer": entity.Layer,
            "geometry": geometry, "unreadable_properties": unreadable}


def inspect_dwg(path: Path, settings: Settings) -> dict:
    source = path.resolve()
    if source.suffix.lower() != ".dwg" or not source.is_file():
        raise AutoCADConnectionError("Expected an existing DWG file.", details={"path": str(source)})
    connection = AutoCadConnection(progid=settings.autocad_progid, visible=settings.autocad_visible)
    with cad_execution(settings.lock_dir, "dwg-inspection", timeout_s=settings.lock_timeout_s):
        with connection.read_only_document(source) as doc:
            unsupported: Counter[str] = Counter()
            return {
                "source": str(source), "insunits": doc.GetVariable("INSUNITS"),
                "layers": [layer.Name for layer in doc.Layers],
                "layouts": [{"name": item.Name, "model": bool(item.ModelType),
                             "tab_order": item.TabOrder} for item in doc.Layouts],
                "model_space": [_entity(item, unsupported) for item in doc.ModelSpace],
                "paper_space": {
                    item.Name: [_entity(entity, unsupported) for entity in item.Block]
                    for item in doc.Layouts if not item.ModelType
                },
                "block_definitions": {
                    item.Name: [_entity(entity, unsupported) for entity in item]
                    for item in doc.Blocks if not item.IsLayout and not item.IsXRef
                },
                "external_references": [item.Name for item in doc.Blocks if item.IsXRef],
                "unsupported_entity_types": dict(unsupported),
            }
