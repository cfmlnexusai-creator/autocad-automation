"""Approved edits in an isolated revision, with native before/after comparison.

Every edit is predicted in Python first and the saved drawing is compared
with that prediction, so a drawing is never accepted because AutoCAD
reported no error. See domain/entity_edits.py for what can be predicted.
"""
import copy
import math
from pathlib import Path

from domain.entity_edits import (
    ADDITIVE_KINDS,
    TRANSFORMABLE_TYPES,
    transform_for,
    transform_geometry,
)
from domain.exceptions import DrawingValidationError
from infrastructure.autocad.execution_lock import cad_execution
from infrastructure.autocad.reference_drawing import _connection


def expected_after(before, changes):
    expected = copy.deepcopy(before)
    entities = {entity["handle"]: entity for entity in expected["model_space"]}
    seen = set()
    applied: set[tuple[str, str]] = set()
    deleted: set[str] = set()
    for change in changes:
        handle = change.handle
        kind = getattr(change, "kind", None)

        if handle in deleted:
            raise DrawingValidationError(
                f"Entity {handle} is deleted by this revision; it cannot also be edited.")

        item = entities.get(handle)
        if not item:
            raise DrawingValidationError(f"Expected a unique model-space handle, got {handle}.")

        if kind is None:
            # A value edit rewrites one property, so two of them on one entity
            # would be ambiguous about which value wins.
            if handle in seen:
                raise DrawingValidationError(
                    f"Expected a unique model-space handle, got {handle}.")
        else:
            # Edits of different kinds compose -- moving an entity and changing
            # its layer is one ordinary instruction -- but repeating a kind is
            # ambiguous, and anything after a delete has nothing to act on.
            if (handle, kind) in applied:
                raise DrawingValidationError(
                    f"Entity {handle} already has a {kind} edit in this revision.")
            applied.add((handle, kind))
            _apply_expected_edit(expected, entities, item, change)
            if kind == "delete":
                deleted.add(handle)
            seen.add(handle)
            continue

        geometry = item["geometry"]

        if hasattr(change, "new_text"):
            if item["type"] != "AcDbText" or geometry.get("TextString") != change.old_text or change.old_text == change.new_text:
                raise DrawingValidationError(f"Text {handle} differs from the approved starting value or is unchanged.")
            geometry["TextString"] = change.new_text
        else:
            if item["type"] != "AcDbCircle" or geometry.get("Radius") != change.old_radius or change.old_radius == change.new_radius:
                raise DrawingValidationError(f"Circle {handle} differs from the approved starting radius or is unchanged.")
            geometry["Radius"] = change.new_radius
        seen.add(handle)
    return expected


def _apply_expected_edit(expected, entities, item, change):
    """What the drawing should hold after one native edit."""
    kind = change.kind
    handle = change.handle

    if kind == "delete":
        expected["model_space"] = [e for e in expected["model_space"] if e["handle"] != handle]
        entities.pop(handle, None)
        return

    if kind == "set_layer":
        if item["layer"] == change.new_layer:
            raise DrawingValidationError(
                f"Entity {handle} is already on layer {change.new_layer!r}."
            )
        item["layer"] = change.new_layer
        # Naming a layer that is not in the drawing creates it, which is what a
        # drafter means by "put it on DRILL". The prediction has to say so, or
        # the new layer would look like an unexplained change.
        if change.new_layer not in expected["layers"]:
            expected["layers"] = [*expected["layers"], change.new_layer]
            expected["layer_linetypes"] = {**expected["layer_linetypes"],
                                           change.new_layer: "Continuous"}
        return

    if item["type"] not in TRANSFORMABLE_TYPES:
        raise DrawingValidationError(
            f"A {kind} of {item['type']} cannot be predicted exactly, so it is not "
            "applied. Supported types: " + ", ".join(sorted(TRANSFORMABLE_TYPES)) + "."
        )
    if item.get("unreadable_properties"):
        raise DrawingValidationError(
            f"Entity {handle} has unreadable properties "
            f"{item['unreadable_properties']}, so the result cannot be verified."
        )

    transform = transform_for(change)
    if kind == "move" and change.dx == 0 and change.dy == 0:
        raise DrawingValidationError(f"Move of {handle} has no displacement.")
    if kind == "rotate" and change.angle_degrees % 360 == 0:
        raise DrawingValidationError(f"Rotation of {handle} has no effect.")
    if kind == "scale" and change.factor == 1:
        raise DrawingValidationError(f"Scale of {handle} has no effect.")

    moved = transform_geometry(item["geometry"], transform, item["type"])

    if kind in ADDITIVE_KINDS:
        # The copy's handle is assigned by AutoCAD, so the prediction records a
        # new entity to be matched on its geometry rather than its identity.
        expected["model_space"].append({
            "handle": None, "type": item["type"], "layer": item["layer"],
            "geometry": moved, "unreadable_properties": [],
            "copied_from": handle,
        })
        return

    item["geometry"] = moved


def apply_changes(candidate: Path, changes, settings):
    from win32com.client import Dispatch
    connection = _connection(settings)
    with cad_execution(settings.lock_dir, "edit-staged-revision", timeout_s=settings.lock_timeout_s):
        doc = connection.connect().Documents.Open(str(candidate.resolve()), False)
        try:
            if doc.ReadOnly or Path(doc.FullName).resolve() != candidate.resolve():
                raise DrawingValidationError("AutoCAD did not open the staged drawing for writing.")
            model = connection.read_com(lambda: doc.ModelSpace)
            objects = {}
            for index in range(connection.read_com(lambda: model.Count)):
                item = connection.read_com(lambda: Dispatch(model.Item(index)._oleobj_))
                objects[connection.read_com(lambda: item.Handle)] = item
            handles = None
            for change in changes:
                if getattr(change, "kind", None) == "create_sheet":
                    from infrastructure.autocad.sheet_view import create_view
                    handles = create_view(connection, doc, change)
                    continue
                item = objects[change.handle]
                kind = getattr(change, "kind", None)
                if kind is not None:
                    _apply_native_edit(connection, doc, item, change)
                    continue
                if hasattr(change, "new_text"):
                    if item.ObjectName != "AcDbText" or item.TextString != change.old_text:
                        raise DrawingValidationError(f"Text {change.handle} differs from the approved edit.")
                    item.TextString = change.new_text
                else:
                    if item.ObjectName != "AcDbCircle" or item.Radius != change.old_radius:
                        raise DrawingValidationError(f"Circle {change.handle} differs from the approved edit.")
                    item.Radius = change.new_radius
            doc.Save()
            return handles
        finally:
            connection.close_document(doc)


def _apply_native_edit(connection, doc, item, change):
    """Perform one edit through AutoCAD's own methods, by handle."""
    kind = change.kind
    if kind == "delete":
        item.Delete()
    elif kind == "set_layer":
        _ensure_layer(connection, doc, change.new_layer)
        item.Layer = change.new_layer
    elif kind == "move":
        item.Move(_p3(0, 0), _p3(change.dx, change.dy))
    elif kind == "copy":
        clone = connection.read_com(item.Copy)
        clone.Move(_p3(0, 0), _p3(change.dx, change.dy))
    elif kind == "rotate":
        item.Rotate(_p3(*change.base_point), math.radians(change.angle_degrees))
    elif kind == "scale":
        item.ScaleEntity(_p3(*change.base_point), change.factor)
    else:  # pragma: no cover - the discriminated union prevents this
        raise DrawingValidationError(f"Unsupported edit {kind!r}.")


def _ensure_layer(connection, doc, name):
    """Add a layer if the drawing has not got one. Existing layers are untouched."""
    layers = connection.read_com(lambda: doc.Layers)
    for index in range(connection.read_com(lambda: layers.Count)):
        if connection.read_com(lambda: layers.Item(index).Name) == name:
            return
    connection.read_com(lambda: layers.Add(name))


def _p3(x, y, z=0.0):
    """A point as the variant array AutoCAD's COM methods require."""
    from win32com.client import VARIANT
    import pythoncom

    return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (float(x), float(y), float(z)))


def verify_revision(expected, actual, changes=()):
    """Compare the saved drawing with what was predicted for it.

    Entities no edit named are compared exactly: that comparison is the
    guarantee that unrelated geometry was preserved. Entities an edit did name
    are compared numerically, because a transform AutoCAD applies in double
    precision will not reproduce Python's arithmetic bit for bit.
    """
    # AutoCAD recalculates text extents and its secondary insertion coordinate
    # when the string changes. Preserve and compare the actual alignment anchor.
    edited = {c.handle for c in changes if hasattr(c, "new_text")}
    for snapshot in (expected, actual):
        for entity in snapshot["model_space"]:
            if entity["handle"] in edited:
                geometry = entity["geometry"]
                geometry.pop("BoundingBox", None)
                if geometry["Alignment"] in (9, 10, 11):
                    geometry.pop("InsertionPoint", None)

    transformed = {c.handle for c in changes if getattr(c, "kind", None)
                   in ("move", "rotate", "scale")}
    added = [e for e in expected["model_space"] if e.get("handle") is None]

    if added or transformed:
        _compare_model_space(expected, actual, transformed, added)
        expected = {k: v for k, v in expected.items() if k != "model_space"}
        actual = {k: v for k, v in actual.items() if k != "model_space"}

    differences = [key for key in expected if key != "source" and expected[key] != actual.get(key)]
    if differences:
        raise DrawingValidationError("Saved revision differs from the approved change.",
                                     details={"changed_sections": differences})


#: A transform is applied by AutoCAD in double precision; this is the largest
#: discrepancy accepted between its arithmetic and Python's.
TRANSFORM_TOLERANCE = 1e-6


def _compare_model_space(expected, actual, transformed, added):
    predicted = [e for e in expected["model_space"] if e.get("handle") is not None]
    by_handle = {e["handle"]: e for e in actual["model_space"]}

    for entity in predicted:
        handle = entity["handle"]
        found = by_handle.pop(handle, None)
        if found is None:
            raise DrawingValidationError(
                f"Entity {handle} is missing from the saved revision.",
                details={"handle": handle, "type": entity["type"]})
        if handle in transformed:
            problems = _geometry_differences(entity, found)
            if problems:
                raise DrawingValidationError(
                    f"Transformed entity {handle} does not match the prediction.",
                    details={"handle": handle, "problems": problems[:6]})
        elif entity != found:
            # Untouched geometry must be byte-identical. This is what proves
            # that editing one entity did not disturb any other.
            raise DrawingValidationError(
                "An entity no edit named was changed in the saved revision.",
                details={"handle": handle, "type": entity["type"]})

    for new_entity in added:
        match = None
        for handle, candidate in by_handle.items():
            if candidate["type"] != new_entity["type"]:
                continue
            if candidate["layer"] != new_entity["layer"]:
                continue
            if not _geometry_differences(new_entity, candidate):
                match = handle
                break
        if match is None:
            raise DrawingValidationError(
                "The copied entity is not in the saved revision with the expected geometry.",
                details={"copied_from": new_entity.get("copied_from"),
                         "type": new_entity["type"]})
        new_entity["handle"] = match
        by_handle.pop(match)

    if by_handle:
        raise DrawingValidationError(
            "The saved revision holds entities the approved change does not account for.",
            details={"unexpected_handles": sorted(by_handle)[:10]})


def _geometry_differences(expected_entity, actual_entity):
    problems = []
    if expected_entity["type"] != actual_entity["type"]:
        problems.append(f"type {expected_entity['type']} != {actual_entity['type']}")
    if expected_entity["layer"] != actual_entity["layer"]:
        problems.append(f"layer {expected_entity['layer']} != {actual_entity['layer']}")
    want, got = expected_entity["geometry"], actual_entity["geometry"]
    for name, value in want.items():
        if name not in got:
            problems.append(f"{name} is missing")
            continue
        if not _close(value, got[name]):
            problems.append(f"{name}: expected {value!r}, found {got[name]!r}")
    return problems


def _close(expected, actual):
    """Numeric comparison with a tolerance; everything else compared exactly."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected == actual
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        scale = max(1.0, abs(float(expected)), abs(float(actual)))
        return abs(float(expected) - float(actual)) <= TRANSFORM_TOLERANCE * scale
    if isinstance(expected, (list, tuple)) and isinstance(actual, (list, tuple)):
        return len(expected) == len(actual) and all(
            _close(a, b) for a, b in zip(expected, actual))
    if isinstance(expected, dict) and isinstance(actual, dict):
        return expected.keys() == actual.keys() and all(
            _close(v, actual[k]) for k, v in expected.items())
    return expected == actual
