"""Native selection, reproduction and verification of a DWG reference."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from config.settings import Settings
from domain.exceptions import AutoCADConnectionError, DrawingValidationError
from infrastructure.autocad.connection import AutoCadConnection, _is_busy
from infrastructure.autocad.dwg_inspector import _entity
from infrastructure.autocad.execution_lock import cad_execution


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _connection(settings: Settings) -> AutoCadConnection:
    return AutoCadConnection(progid=settings.autocad_progid, visible=settings.autocad_visible)


def inspect_region(source: Path, bounds: tuple[float, float, float, float],
                   settings: Settings) -> dict:
    """Return native handles fully within or touching a finite WCS review box."""
    xmin, ymin, xmax, ymax = bounds
    if not all(map(math.isfinite, bounds)) or xmin >= xmax or ymin >= ymax:
        raise DrawingValidationError("Expected finite region bounds xmin ymin xmax ymax.")
    connection = _connection(settings)
    source = source.resolve()
    if source.suffix.lower() != ".dwg" or not source.is_file():
        raise DrawingValidationError("Choose an existing source DWG.")
    source_hash = _sha256(source)
    inside, crossing, unreadable = [], [], []
    with cad_execution(settings.lock_dir, "reference-region", timeout_s=settings.lock_timeout_s):
        with connection.read_only_document(source) as doc:
            read = connection.read_com
            model = read(lambda: doc.ModelSpace)
            for i in range(read(lambda: model.Count)):
                item = read(lambda: model.Item(i))
                handle = read(lambda: item.Handle)
                try:
                    low, high = read(item.GetBoundingBox)
                except AutoCADConnectionError:
                    raise
                except Exception as exc:
                    if _is_busy(exc) or not hasattr(exc, "hresult"):
                        raise
                    unreadable.append(handle)
                    continue
                if high[0] < xmin or low[0] > xmax or high[1] < ymin or low[1] > ymax:
                    continue
                entry = {"handle": handle, "type": read(lambda: item.ObjectName),
                         "layer": read(lambda: item.Layer), "bounds": [low, high]}
                if xmin <= low[0] <= high[0] <= xmax and ymin <= low[1] <= high[1] <= ymax:
                    inside.append(entry)
                else:
                    crossing.append(entry)
    if source_hash != _sha256(source):
        raise DrawingValidationError("Source DWG changed during region inspection.")
    return {"source": str(source), "source_sha256": source_hash, "bounds": bounds,
            "inside": inside, "crossing": crossing, "unreadable_bounds": unreadable}


def _stable_properties(value):
    if isinstance(value, dict):
        return {key: _stable_properties(item) for key, item in value.items()
                if key not in {"handle", "unreadable_properties"}}
    if isinstance(value, (tuple, list)):
        return [_stable_properties(item) for item in value]
    if isinstance(value, float):
        rounded = round(value, 7)
        return 0.0 if not rounded else rounded
    return value


def _fingerprints(entities) -> Counter:
    return Counter(json.dumps(_stable_properties(entity), sort_keys=True) for entity in entities)


def _document_snapshot(doc, objects, read, unknown) -> list[dict]:
    """Canonicalize anonymous definitions by their native content and base point."""
    definitions: dict[str, str] = {}
    layers: dict[str, dict] = {}

    def property_or_none(obj, name):
        try:
            return getattr(obj, name)
        except AttributeError:
            return None
        except Exception as exc:
            if getattr(exc, "hresult", None) in (-2147352573, -2147352570):
                return None
            raise

    def color_signature(obj):
        color = property_or_none(obj, "TrueColor")
        if color is None:
            return None
        return {prop: property_or_none(color, prop)
                for prop in ("ColorMethod", "ColorIndex", "Red", "Green", "Blue")}

    def snapshot(item, visiting: frozenset[str]) -> dict:
        entity = read(lambda: _entity(item, unknown))
        entity["display"] = {prop: read(lambda: property_or_none(item, prop))
                             for prop in ("Linetype", "Lineweight")}
        entity["display"]["color"] = read(lambda: color_signature(item))
        layer_name = entity["layer"]
        if layer_name not in layers:
            layer = read(lambda: doc.Layers.Item(layer_name))
            layers[layer_name] = {prop: read(lambda: property_or_none(layer, prop))
                                  for prop in ("Linetype", "Lineweight", "Plottable")}
            layers[layer_name]["color"] = read(lambda: color_signature(layer))
        entity["layer_properties"] = layers[layer_name]
        if entity["type"] != "AcDbBlockReference":
            return entity
        geometry = entity["geometry"]
        name = geometry["Name"]
        if name in visiting:
            raise DrawingValidationError("A circular block dependency cannot be verified.")
        if name not in definitions:
            definition = read(lambda: doc.Blocks.Item(name))
            if read(lambda: definition.IsXRef):
                raise DrawingValidationError("Resolve the external block reference before copying.")
            contents = [snapshot(read(lambda: definition.Item(i)), visiting | {name})
                        for i in range(read(lambda: definition.Count))]
            fingerprint = {
                "origin": _stable_properties(read(lambda: property_or_none(definition, "Origin"))),
                "entities": dict(_fingerprints(contents)),
            }
            definitions[name] = hashlib.sha256(
                json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
        geometry["definition_sha256"] = definitions[name]
        for key in ("Name", "EffectiveName"):
            if geometry.get(key, "").startswith("*"):
                geometry[key] = "<anonymous>"
        return entity

    return [snapshot(item, frozenset()) for item in objects]


def reproduce_selection(source: Path, output: Path, source_hash: str,
                        handles: list[str], settings: Settings) -> dict:
    """Wblock an explicit model-space selection and publish only after readback."""
    import pythoncom
    from win32com.client import VARIANT

    started = perf_counter()
    source, output = source.resolve(), output.resolve()
    if (source.suffix.lower() != ".dwg" or not source.is_file()
            or output.suffix.lower() != ".dwg" or output.exists()):
        raise DrawingValidationError("Choose an existing source DWG and a new output DWG.")
    if source_hash != _sha256(source):
        raise DrawingValidationError("The source hash differs from the reviewed selection.")
    handles = [handle.upper() for handle in handles]
    if (not handles or len(set(handles)) != len(handles)
            or any(not re.fullmatch(r"[0-9A-F]{1,16}", handle) for handle in handles)):
        raise DrawingValidationError("Provide a nonempty list of unique hexadecimal handles.")

    connection = _connection(settings)
    read = connection.read_com
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="dwg-selection-", dir=output.parent) as folder:
        candidate = Path(folder) / "reference.dwg"
        source_unknown: Counter[str] = Counter()
        with cad_execution(settings.lock_dir, "reference-copy", timeout_s=settings.lock_timeout_s):
            with connection.read_only_document(source) as doc:
                model_id = read(lambda: doc.ModelSpace.ObjectID)
                units = read(lambda: doc.GetVariable("INSUNITS"))
                objects = [read(lambda: doc.HandleToObject(handle)) for handle in handles]
                for item in objects:
                    if read(lambda: item.OwnerID) != model_id:
                        raise DrawingValidationError("Selection includes a non-model-space entity.")
                expected = _document_snapshot(doc, objects, read, source_unknown)
                selection = read(lambda: doc.SelectionSets.Add("Reference_" + uuid4().hex))
                try:
                    variants = VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_DISPATCH, objects)
                    read(lambda: selection.AddItems(variants))
                    read(lambda: doc.Wblock(str(candidate), selection))
                finally:
                    read(selection.Delete)
            with connection.read_only_document(candidate) as doc:
                model = read(lambda: doc.ModelSpace)
                unknown: Counter[str] = Counter()
                got = _document_snapshot(
                    doc, (read(lambda: model.Item(i)) for i in range(read(lambda: model.Count))),
                    read, unknown,
                )
                got_units = read(lambda: doc.GetVariable("INSUNITS"))

        if _sha256(source) != source_hash:
            raise DrawingValidationError("Source DWG changed while reproducing the selection.")
        wanted, actual = _fingerprints(expected), _fingerprints(got)
        if units != got_units or wanted != actual:
            raise DrawingValidationError(
                "Saved selection differs from the source reference. Output was withheld.",
                details={"source_units": units, "output_units": got_units,
                         "missing": sum((wanted - actual).values()),
                         "extra": sum((actual - wanted).values()),
                         "missing_types": dict(Counter(json.loads(value)["type"]
                                                       for value in wanted - actual)),
                         "extra_types": dict(Counter(json.loads(value)["type"]
                                                     for value in actual - wanted)),
                         "first_source_difference": next(iter(wanted - actual), None),
                         "first_copy_difference": next(iter(actual - wanted), None)},
            )
        candidate_hash = _sha256(candidate)
        # The staging file lives on the same volume. Windows rename fails if
        # another process has already claimed the requested final name.
        candidate.rename(output)
    return {"workflow": "native-reference-reproduction", "source_sha256": source_hash,
            "output_sha256": candidate_hash, "handles": handles, "insunits": units,
            "entity_count": len(got), "entity_types": dict(Counter(e["type"] for e in got)),
            "types_without_detailed_property_readback": dict(source_unknown),
            "properties_unreadable": dict(Counter(
                f'{entity["type"]}.{name}' for entity in expected
                for name in entity["unreadable_properties"])),
            "source_unchanged": True, "native_selection_matches": True,
            "engineering_approval": "not_performed",
            "elapsed_s": round(perf_counter() - started, 3)}
