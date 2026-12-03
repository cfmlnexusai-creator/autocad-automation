"""Read native DWG entities through AutoCAD without saving the document."""

from collections import Counter
from pathlib import Path

from config.settings import Settings
from domain.exceptions import AutoCADConnectionError
from infrastructure.autocad.connection import AutoCadConnection, _is_busy
from infrastructure.autocad.execution_lock import cad_execution


_PROPERTIES = {
    "AcDbLine": ("StartPoint", "EndPoint"),
    "AcDbPolyline": ("Coordinates", "Closed", "Elevation", "Normal"),
    "AcDb2dPolyline": ("Coordinates", "Closed", "Elevation", "Normal"),
    "AcDb3dPolyline": ("Coordinates", "Closed"),
    "AcDbCircle": ("Center", "Radius", "Normal"),
    "AcDbArc": ("Center", "Radius", "StartAngle", "EndAngle", "Normal"),
    "AcDbLeader": ("Coordinates", "StyleName", "Type", "ArrowheadType", "ArrowheadSize"),
    "AcDbSpline": ("ControlPoints", "FitPoints", "Knots", "Weights", "Degree", "Closed"),
    "AcDbEllipse": ("Center", "MajorAxis", "RadiusRatio", "StartParameter", "EndParameter", "Normal"),
    "AcDbText": ("TextString", "InsertionPoint", "TextAlignmentPoint",
                 "Height", "Rotation", "Alignment", "StyleName", "ScaleFactor"),
    "AcDbAttributeDefinition": ("TagString", "TextString", "PromptString", "InsertionPoint",
                                "Height", "Rotation", "Alignment", "StyleName", "Constant"),
    "AcDbMText": ("TextString", "InsertionPoint", "Height", "Rotation",
                  "Width", "AttachmentPoint", "StyleName"),
    "AcDbBlockReference": ("Name", "EffectiveName", "InsertionPoint", "Rotation",
                           "XScaleFactor", "YScaleFactor", "ZScaleFactor", "Normal"),
    "AcDbHatch": ("PatternName", "PatternAngle", "PatternScale", "NumberOfLoops",
                  "Area", "AssociativeHatch", "Elevation", "Normal"),
    "AcDbViewport": ("Center", "Width", "Height", "Target", "Direction",
                     "CustomScale", "TwistAngle", "Clipped", "ViewportOn"),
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
        except Exception as exc:
            if not isinstance(exc, AttributeError) and _is_busy(exc):
                raise
            unreadable.append(name)
    if kind in ("AcDbText", "AcDbMText"):
        try:
            geometry["BoundingBox"] = entity.GetBoundingBox()
        except Exception as exc:
            if not isinstance(exc, AttributeError) and _is_busy(exc):
                raise
            unreadable.append("BoundingBox")
    if kind in ("AcDbPolyline", "AcDb2dPolyline") and "Coordinates" in geometry:
        stride = 2 if kind == "AcDbPolyline" else 3
        count = len(geometry["Coordinates"]) // stride
        try:
            geometry["Bulges"] = [
                entity.GetBulge(i) for i in range(count if geometry.get("Closed") else count - 1)
            ]
        except Exception as exc:
            if not isinstance(exc, AttributeError) and _is_busy(exc):
                raise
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
            except Exception as exc:
                if not isinstance(exc, AttributeError) and _is_busy(exc):
                    raise
                unreadable.append(method)
    handle, layer = entity.Handle, entity.Layer
    if names is None:
        unsupported[kind] += 1
    return {"handle": handle, "type": kind, "layer": layer,
            "geometry": geometry, "unreadable_properties": unreadable}


def inspect_dwg(path: Path, settings: Settings) -> dict:
    source = path.resolve()
    if source.suffix.lower() != ".dwg" or not source.is_file():
        raise AutoCADConnectionError("Expected an existing DWG file.", details={"path": str(source)})
    connection = AutoCadConnection(progid=settings.autocad_progid, visible=settings.autocad_visible)
    with cad_execution(settings.lock_dir, "dwg-inspection", timeout_s=settings.lock_timeout_s):
        with connection.read_only_document(source) as doc:
            unsupported: Counter[str] = Counter()
            read = connection.read_com
            def items(collection):
                count = read(lambda: collection.Count)
                return (read(lambda: collection.Item(index)) for index in range(count))

            def entities(collection):
                return [read(lambda: _entity(item, unsupported)) for item in items(collection)]

            layouts = list(items(read(lambda: doc.Layouts)))
            blocks = list(items(read(lambda: doc.Blocks)))
            model = entities(read(lambda: doc.ModelSpace))
            papers = {}
            layout_info = []
            for item in layouts:
                name, model_type, order = read(lambda: (item.Name, item.ModelType, item.TabOrder))
                layout_info.append({"name": name, "model": bool(model_type), "tab_order": order})
                if not model_type:
                    papers[name] = entities(read(lambda: item.Block))
            definitions = {}
            xrefs = []
            for item in blocks:
                name, is_layout, is_xref = read(lambda: (item.Name, item.IsLayout, item.IsXRef))
                if is_xref:
                    xrefs.append(name)
                elif not is_layout:
                    definitions[name] = entities(item)
            layers = {
                read(lambda: layer.Name): read(lambda: layer.Linetype)
                for layer in items(read(lambda: doc.Layers))
            }
            return {
                "source": str(source), "insunits": read(lambda: doc.GetVariable("INSUNITS")),
                "layers": list(layers),
                "layer_linetypes": layers,
                "layouts": layout_info, "model_space": model, "paper_space": papers,
                "block_definitions": definitions, "external_references": xrefs,
                "unsupported_entity_types": dict(unsupported),
            }
