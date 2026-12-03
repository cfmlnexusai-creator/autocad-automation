"""Approved circle edits in an isolated revision, with native before/after comparison."""
import copy
from pathlib import Path

from domain.exceptions import DrawingValidationError
from infrastructure.autocad.execution_lock import cad_execution
from infrastructure.autocad.reference_drawing import _connection


def expected_after(before, changes):
    expected = copy.deepcopy(before)
    entities = {entity["handle"]: entity for entity in expected["model_space"]}
    seen = set()
    for change in changes:
        handle = change.handle
        item = entities.get(handle)
        if handle in seen or not item:
            raise DrawingValidationError(f"Expected a unique model-space handle, got {handle}.")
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
            for change in changes:
                item = objects[change.handle]
                if hasattr(change, "new_text"):
                    if item.ObjectName != "AcDbText" or item.TextString != change.old_text:
                        raise DrawingValidationError(f"Text {change.handle} differs from the approved edit.")
                    item.TextString = change.new_text
                else:
                    if item.ObjectName != "AcDbCircle" or item.Radius != change.old_radius:
                        raise DrawingValidationError(f"Circle {change.handle} differs from the approved edit.")
                    item.Radius = change.new_radius
            doc.Save()
        finally:
            connection.close_document(doc)


def verify_revision(expected, actual, changes=()):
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

    differences = [key for key in expected if key != "source" and expected[key] != actual.get(key)]
    if differences:
        raise DrawingValidationError("Saved revision differs from the approved change.", details={"changed_sections": differences})
